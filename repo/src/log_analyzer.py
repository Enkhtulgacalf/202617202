#!/usr/bin/env python3
"""Concurrent Log File Analyzer.

Reads one or more log files, splits the work between several worker
processes, counts the log message types (CRITICAL, ERROR, WARNING, INFO,
DEBUG), and prints / saves a summary report.

How it works (short version)
----------------------------
1. The main process checks every input path (missing, unreadable, binary ...).
2. Every valid file is cut into byte ranges ("chunks"), for example 4 MiB each.
3. Worker processes take chunks from a task queue, count the lines in their
   chunk, and send a small result back through a result queue.
4. The main process adds all results together and writes the report.
5. Ctrl+C / SIGTERM: the main process stops all workers and exits without
   leaving a half-written report.

Usage examples
--------------
    python log_analyzer.py sample_logs/app.log
    python log_analyzer.py sample_logs -w 4 -o report.txt --json report.json
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import queue
import re
import signal
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024  # bytes handled by one worker task
LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")
ALIASES = {  # other spellings that are mapped to the five levels above
    "FATAL": "CRITICAL",
    "CRIT": "CRITICAL",
    "ERR": "ERROR",
    "WARN": "WARNING",
    "TRACE": "DEBUG",
}
# The FIRST level word in a line decides its type (case does not matter).
LEVEL_RE = re.compile(
    r"\b(CRITICAL|FATAL|CRIT|ERROR|ERR|WARNING|WARN|INFO|DEBUG|TRACE)\b",
    re.IGNORECASE,
)
DIGITS_RE = re.compile(r"\d+")
MAX_DISTINCT_ERRORS = 1000  # per chunk, keeps memory small for huge logs
MESSAGE_WIDTH = 100

EXIT_OK = 0  # everything worked
EXIT_PARTIAL = 1  # report written, but something was skipped or failed
EXIT_USAGE = 2  # bad options, or no usable input file
# Interrupted by a signal: 128 + signal number (Ctrl+C -> 130)


class NoUsableInput(Exception):
    """No input file could be analyzed. `problems` explains why."""

    def __init__(self, problems):
        super().__init__("no usable log file")
        self.problems = list(problems)


class Interrupted(Exception):
    """Raised by the signal handler when the user stops the program."""

    def __init__(self, signum):
        super().__init__(f"interrupted by signal {signum}")
        self.signum = signum


# --------------------------------------------------------------------------
# Reading one chunk (runs inside a worker process)
# --------------------------------------------------------------------------


def classify_line(text):
    """Return (level, message). level is None when the line has no level word."""
    match = LEVEL_RE.search(text)
    if match is None:
        return None, ""
    word = match.group(1).upper()
    level = ALIASES.get(word, word)
    message = text[match.end():].strip(" \t:-|[]()")
    return level, message


def normalize_message(message):
    """Replace numbers so 'timeout after 30s' and 'timeout after 45s' match."""
    message = DIGITS_RE.sub("#", message).strip()
    return message[:MESSAGE_WIDTH] if message else "(no message)"


def process_chunk(path, start, end):
    """Count the lines of `path` whose first byte lies in [start, end).

    Because every line belongs to exactly one chunk (the chunk where it
    starts), no line is counted twice or lost at chunk borders.
    """
    levels = Counter()
    errors = Counter()
    blank = 0
    unclassified = 0

    with open(path, "rb") as handle:
        position = start
        if start > 0:
            # Go one byte back and skip the rest of the line that began in
            # the previous chunk. We land on the first line starting >= start.
            handle.seek(start - 1)
            position = start - 1 + len(handle.readline())

        while position < end:
            raw = handle.readline()
            if not raw:
                break
            position += len(raw)

            text = raw.decode("utf-8", errors="replace")
            if not text.strip():
                blank += 1
                continue

            level, message = classify_line(text)
            if level is None:
                unclassified += 1
                continue
            levels[level] += 1
            if level in ("ERROR", "CRITICAL"):
                errors[normalize_message(message)] += 1

    return {
        "start": start,
        "end": end,
        "levels": dict(levels),
        "blank": blank,
        "unclassified": unclassified,
        "errors": dict(errors.most_common(MAX_DISTINCT_ERRORS)),
        "pid": os.getpid(),
    }


def worker_main(task_queue, result_queue):
    """Worker loop: take a chunk, analyze it, send back the result.

    A task is (file_index, path, start, end). `None` means "no more work".
    A problem in one chunk is reported back instead of killing the worker.
    """
    # Ctrl+C is sent to the whole process group. The main process handles it
    # and stops the workers, so workers ignore SIGINT themselves.
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    while True:
        task = task_queue.get()
        if task is None:
            break
        file_index, path, start, end = task
        try:
            result = process_chunk(path, start, end)
            result["file_index"] = file_index
            result_queue.put(("ok", result))
        except Exception as exc:  # report the problem, keep the worker alive
            result_queue.put(
                (
                    "error",
                    {
                        "file_index": file_index,
                        "path": path,
                        "start": start,
                        "end": end,
                        "message": f"{type(exc).__name__}: {exc}",
                    },
                )
            )


# --------------------------------------------------------------------------
# Checking the input (main process)
# --------------------------------------------------------------------------


def check_readable(path):
    """Return None if `path` is a readable text file, else a short reason."""
    if not os.path.exists(path):
        return "file not found"
    if not os.path.isfile(path):
        return "not a regular file"
    try:
        with open(path, "rb") as handle:
            head = handle.read(4096)
    except PermissionError:
        return "permission denied"
    except OSError as exc:
        return f"cannot be read ({exc.strerror})"
    if b"\x00" in head:
        return "does not look like a text log file (binary data)"
    return None


def discover_files(inputs, problems):
    """Expand directories to their *.log files and drop unusable paths.

    Returns a list of (path, size). Reasons for skipping go into `problems`.
    """
    files = []
    seen = set()

    def note_walk_error(error):
        problems.append(f"{error.filename}: {error.strerror or error}")

    for item in inputs:
        if os.path.isdir(item):
            candidates = sorted(
                os.path.join(folder, name)
                for folder, _dirs, names in os.walk(item, onerror=note_walk_error)
                for name in names
                if name.lower().endswith(".log")
            )
            if not candidates:
                problems.append(f"{item}: directory contains no .log files")
        else:
            candidates = [item]

        for path in candidates:
            key = os.path.abspath(path)
            if key in seen:
                continue
            seen.add(key)
            reason = check_readable(path)
            if reason:
                problems.append(f"{path}: {reason}")
                continue
            files.append((path, os.path.getsize(path)))
    return files


def plan_tasks(files, chunk_size):
    """Cut every file into byte ranges. Empty files produce no tasks."""
    tasks = []
    for index, (path, size) in enumerate(files):
        for start in range(0, size, chunk_size):
            tasks.append((index, path, start, min(start + chunk_size, size)))
    return tasks


# --------------------------------------------------------------------------
# Running the workers (main process)
# --------------------------------------------------------------------------


def stop_workers(processes):
    """Terminate every worker and wait for it, so no process is left behind."""
    for process in processes:
        if process.pid is not None and process.is_alive():
            process.terminate()
    for process in processes:
        if process.pid is None:
            continue
        process.join(timeout=3)
        if process.is_alive():
            process.kill()
            process.join()


def run_workers(tasks, worker_count):
    """Run all tasks on `worker_count` processes.

    Returns (results, failures, lost, crashed_exit_codes).
    - results:  list of chunk results
    - failures: chunks that raised an error inside a worker
    - lost:     number of chunks that never answered (worker died)
    """
    # "spawn" behaves the same on Windows, macOS and Linux and is safe to use
    # from a web server that has several threads.
    context = mp.get_context("spawn")
    task_queue = context.Queue()
    result_queue = context.Queue()

    for task in tasks:
        task_queue.put(task)
    for _ in range(worker_count):
        task_queue.put(None)  # one "stop" marker per worker

    processes = [
        context.Process(target=worker_main, args=(task_queue, result_queue), daemon=True)
        for _ in range(worker_count)
    ]

    results, failures = [], []
    try:
        for process in processes:
            process.start()

        received = 0
        while received < len(tasks):
            try:
                kind, payload = result_queue.get(timeout=0.25)
            except queue.Empty:
                if any(process.is_alive() for process in processes):
                    continue
                # All workers are gone: take one last look, then give up.
                try:
                    kind, payload = result_queue.get(timeout=1.0)
                except queue.Empty:
                    break
            received += 1
            (results if kind == "ok" else failures).append(payload)

        for process in processes:
            process.join()
        crashed = [p.exitcode for p in processes if p.exitcode not in (0, None)]
    except BaseException:
        # Ctrl+C, SIGTERM or any bug: never leave worker processes running.
        stop_workers(processes)
        raise
    finally:
        for q in (task_queue, result_queue):
            q.close()
            q.cancel_join_thread()

    return results, failures, len(tasks) - received, crashed


# --------------------------------------------------------------------------
# Analysis and report
# --------------------------------------------------------------------------


def analyze(inputs, workers=None, chunk_size=DEFAULT_CHUNK_SIZE, top=5, labels=None):
    """Analyze the given files / directories and return a report dictionary.

    Raises NoUsableInput if nothing could be read. Never raises for a single
    bad file: problems are listed in report["warnings"] instead.
    """
    labels = labels or {}
    started = time.perf_counter()
    warnings = []

    files = discover_files(inputs, warnings)
    if not files:
        raise NoUsableInput(warnings)

    tasks = plan_tasks(files, chunk_size)
    worker_count = 0
    results, failures, lost, crashed = [], [], 0, []
    if tasks:
        wanted = workers or os.cpu_count() or 1
        worker_count = max(1, min(wanted, len(tasks)))
        results, failures, lost, crashed = run_workers(tasks, worker_count)

    per_file = [
        {
            "path": labels.get(path, path),
            "size": size,
            "lines": 0,
            "blank": 0,
            "unclassified": 0,
            "levels": Counter(),
            "complete": True,
        }
        for path, size in files
    ]
    error_messages = Counter()

    for result in results:
        entry = per_file[result["file_index"]]
        entry["levels"].update(result["levels"])
        entry["blank"] += result["blank"]
        entry["unclassified"] += result["unclassified"]
        entry["lines"] += (
            sum(result["levels"].values()) + result["blank"] + result["unclassified"]
        )
        error_messages.update(result["errors"])

    for failure in failures:
        per_file[failure["file_index"]]["complete"] = False
        warnings.append(
            f"{labels.get(failure['path'], failure['path'])}: bytes "
            f"{failure['start']}-{failure['end']} skipped ({failure['message']})"
        )
    if lost:
        warnings.append(
            f"{lost} chunk(s) were lost because a worker process ended "
            f"unexpectedly (exit codes: {crashed or 'unknown'}); counts are incomplete"
        )

    totals_levels = Counter()
    for entry in per_file:
        totals_levels.update(entry["levels"])
        entry["levels"] = {level: entry["levels"].get(level, 0) for level in LEVELS}

    return {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "workers": worker_count,
        "chunk_size": chunk_size,
        "chunks": len(tasks),
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "files": per_file,
        "totals": {
            "lines": sum(entry["lines"] for entry in per_file),
            "blank": sum(entry["blank"] for entry in per_file),
            "unclassified": sum(entry["unclassified"] for entry in per_file),
            "levels": {level: totals_levels.get(level, 0) for level in LEVELS},
        },
        "top_errors": [
            {"message": message, "count": count}
            for message, count in error_messages.most_common(top)
        ],
        "warnings": warnings,
        "complete": not failures and not lost,
    }


def format_report(report):
    """Turn a report dictionary into the text summary."""
    totals = report["totals"]
    counted = totals["lines"] - totals["blank"]  # non-blank lines
    rows = []

    def percent(count):
        return f"{(100.0 * count / counted):5.1f}%" if counted else "  0.0%"

    rows.append("Concurrent Log File Analyzer - Summary Report")
    rows.append("=" * 62)
    rows.append(f"Generated      : {report['generated']}")
    rows.append(f"Files analyzed : {len(report['files'])}")
    rows.append(
        f"Workers/chunks : {report['workers']} worker(s), {report['chunks']} chunk(s)"
    )
    rows.append(f"Elapsed time   : {report['elapsed_seconds']:.3f} s")
    rows.append(f"Total lines    : {totals['lines']:,} ({totals['blank']:,} blank)")
    rows.append("")
    rows.append("Message type counts")
    rows.append("-" * 62)
    rows.append(f"{'Type':<14}{'Count':>14}{'Share':>10}")
    for level in LEVELS:
        count = totals["levels"][level]
        rows.append(f"{level:<14}{count:>14,}{percent(count):>10}")
    rows.append(
        f"{'(no level)':<14}{totals['unclassified']:>14,}{percent(totals['unclassified']):>10}"
    )

    rows.append("")
    rows.append("Per file")
    rows.append("-" * 62)
    for entry in report["files"]:
        flag = "" if entry["complete"] else "  [INCOMPLETE]"
        levels = entry["levels"]
        rows.append(f"{entry['path']}{flag}")
        rows.append(
            f"    lines={entry['lines']:,}  "
            + "  ".join(f"{level[:4]}={levels[level]:,}" for level in LEVELS)
            + f"  other={entry['unclassified']:,}"
        )

    if report["top_errors"]:
        rows.append("")
        rows.append(f"Most frequent ERROR/CRITICAL messages (numbers shown as #)")
        rows.append("-" * 62)
        for item in report["top_errors"]:
            rows.append(f"{item['count']:>8,}  {item['message']}")

    if report["warnings"]:
        rows.append("")
        rows.append("Warnings")
        rows.append("-" * 62)
        for warning in report["warnings"]:
            rows.append(f"! {warning}")

    if not report["complete"]:
        rows.append("")
        rows.append("NOTE: some chunks failed, so the counts above are incomplete.")
    return "\n".join(rows) + "\n"


def write_atomic(path, text):
    """Write `text` to `path` so the file is either complete or untouched."""
    directory = os.path.dirname(os.path.abspath(path))
    handle, temp_name = tempfile.mkstemp(dir=directory, prefix=".report-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def positive_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{value}' is not a whole number")
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or greater")
    return number


def non_negative_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{value}' is not a whole number")
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or greater")
    return number


def build_parser():
    parser = argparse.ArgumentParser(
        prog="log_analyzer.py",
        description="Count log message types in log files using several processes.",
        epilog="Exit codes: 0 ok, 1 finished with warnings, 2 bad usage or no usable "
        "file, 128+N stopped by signal N (Ctrl+C = 130).",
    )
    parser.add_argument("paths", nargs="+", help="log files or folders (folders: *.log)")
    parser.add_argument("-w", "--workers", type=positive_int, default=None,
                        help="number of worker processes (default: CPU count)")
    parser.add_argument("-o", "--output", help="also save the text report to this file")
    parser.add_argument("--json", dest="json_path", help="also save the report as JSON")
    parser.add_argument("--chunk-size", type=positive_int, default=DEFAULT_CHUNK_SIZE,
                        help=f"bytes per task (default {DEFAULT_CHUNK_SIZE})")
    parser.add_argument("--top", type=non_negative_int, default=5,
                        help="how many frequent error messages to list (default 5)")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="do not print the report on the screen")
    return parser


def _raise_interrupted(signum, _frame):
    raise Interrupted(signum)


def main(argv=None):
    """Run the program. Returns the exit code."""
    args = build_parser().parse_args(argv)  # bad options end here with code 2

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    # Signal handlers only work in the main thread.
    old_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGINT, signal.SIGTERM):
            old_handlers[signum] = signal.signal(signum, _raise_interrupted)

    try:
        try:
            report = analyze(args.paths, workers=args.workers,
                             chunk_size=args.chunk_size, top=args.top)
        except NoUsableInput as exc:
            print("error: no readable log file to analyze.", file=sys.stderr)
            for problem in exc.problems:
                print(f"  - {problem}", file=sys.stderr)
            return EXIT_USAGE
        except Interrupted as exc:
            print("\nInterrupted: workers stopped, no report written.", file=sys.stderr)
            return 128 + exc.signum

        text = format_report(report)
        if not args.quiet:
            print(text, end="")
        else:
            for warning in report["warnings"]:
                print(f"warning: {warning}", file=sys.stderr)

        exit_code = EXIT_PARTIAL if report["warnings"] else EXIT_OK
        try:
            if args.output:
                write_atomic(args.output, text)
            if args.json_path:
                write_atomic(args.json_path, json.dumps(report, indent=2) + "\n")
        except OSError as exc:
            print(f"error: cannot write the report file: {exc}", file=sys.stderr)
            exit_code = EXIT_PARTIAL
        except Interrupted as exc:
            print("\nInterrupted while saving: report file left unchanged.", file=sys.stderr)
            return 128 + exc.signum
        return exit_code
    finally:
        for signum, handler in old_handlers.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    sys.exit(main())
