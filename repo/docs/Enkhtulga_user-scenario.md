# User Scenarios — Concurrent Log File Analyzer

| Item | Details |
|---|---|
| Student | Enkhtulga 202617202 |
| Date | |
| Document version | v1 |

## 1. Project Overview

The Concurrent Log File Analyzer is a Python-based program designed to analyze log files efficiently using multiple processes. It reads log files, divides the workload among processes, and identifies different types of log messages, such as errors, warnings, and informational messages. The program combines the results and generates a summary report showing the total number of each message type. It also handles exceptions such as missing files, invalid input, and unexpected interruptions.

## 2. Users

| User | Description |
|---|---|
| Server administrator | Runs the program on large server logs to see quickly how many errors and warnings happened. |
| Developer | Analyzes the logs of an application to find the most frequent error messages while debugging. |
| Another program / script | Calls the analyzer from a script (cron job, CI) and reads the exit code and the JSON report. |
| Website visitor | Opens the website, uploads log files in the browser and reads the summary on the page. This is the main way to use the program. |

## 3. Scenarios

### SC-01. Analyze several large log files in parallel (command line)

- **User**: Server administrator
- **Context**: After an incident, the administrator has three big log files (`web.log`, `database.log`, `worker.log`) and wants a summary right away.
- **Goal**: Get the number of CRITICAL, ERROR, WARNING, INFO and DEBUG messages and the most frequent errors, saved to a report file.

**Workflow**

1. The user starts the program with the log files and the number of workers.
2. The program checks that every file exists and is a readable text file.
3. The program cuts each file into byte ranges (chunks) and puts them in a task queue.
4. Worker processes take chunks, count the message types in them, and send the results back.
5. The main process adds all results together, prints the summary, and saves it to the report file.

**Example Execution**

```bash
$ python log_analyzer.py sample_logs -w 2 -o report.txt
Concurrent Log File Analyzer - Summary Report
==============================================================
Files analyzed : 3
Workers/chunks : 2 worker(s), 3 chunk(s)
Total lines    : 60,945 (322 blank)

Type                   Count     Share
CRITICAL                 623      1.0%
ERROR                  5,531      9.1%
WARNING                9,066     15.0%
INFO                  35,929     59.3%
DEBUG                  8,851     14.6%
...
$ echo $?
0
```

**Outcome**: The summary is shown on the screen and `report.txt` is complete. All worker processes have ended. Exit code 0.

### SC-02. Missing file and invalid input

- **User**: Developer
- **Context**: The developer mistypes a file name or gives a binary file or a bad option.
- **Expected behavior**: The program explains the problem, skips only the bad input, and still analyzes the good files. If no file can be used it stops with a clear message and a non-zero exit code. It never crashes with a traceback.

**Workflow**

1. The user gives one good file and one file that does not exist.
2. The program finds the problem in the check step and records a warning.
3. The good file is analyzed normally.
4. The report ends with a "Warnings" section and the exit code is 1.
5. If the user gives only bad files, the program prints the reasons and exits with code 2. A bad option such as `--workers 0` also gives code 2.

**Example Execution**

```bash
$ python log_analyzer.py web.log nope.log
...
Warnings
--------------------------------------------------------------
! nope.log: file not found
$ echo $?
1

$ python log_analyzer.py nope.log
error: no readable log file to analyze.
  - nope.log: file not found
$ echo $?
2
```

**Outcome**: No traceback, no leftover processes, no half-written report. Exit code 1 (partial) or 2 (nothing to analyze).

### SC-03. User stops the program with Ctrl+C

- **User**: Server administrator
- **Context**: The analysis of very large files takes too long and the user presses Ctrl+C (or `kill` sends SIGTERM).
- **Expected behavior**: All worker processes are stopped, the temporary files are removed, and no incomplete report is left on disk.

**Workflow**

1. The program is running with several workers.
2. The user presses Ctrl+C. The main process receives SIGINT (workers ignore it).
3. The main process terminates and joins every worker.
4. The program prints "Interrupted" and exits with code 130 (128 + signal number).

**Example Execution**

```bash
$ python log_analyzer.py huge.log -o report.txt
^C
Interrupted: workers stopped, no report written.
$ echo $?
130
$ ls report.txt
ls: cannot access 'report.txt': No such file or directory
```

**Outcome**: No zombie or orphan processes. An older `report.txt` (if any) is untouched because reports are written to a temp file and then renamed.

### SC-04. Analyze log files on the website

- **User**: Website visitor (administrator or developer)
- **Context**: The program runs on the course server (`http://203.252.136.17:<port>`). The user has one or more log files on their computer.
- **Goal**: See the summary in the browser and download the report.

**Workflow**

1. The user opens the website and drops log files on the upload box (or clicks "Try with sample logs").
2. The user may change the number of workers (1-4), the chunk size and the number of top errors, then clicks "Analyze".
3. The server saves the files in a temporary folder, runs the same multi-process analysis, and deletes the folder.
4. The result page shows totals, bars for each message type, a per-file table, the most frequent errors and any warnings.
5. The user clicks "Download .txt" or "Download .json" to keep the report.
6. If a file is binary or no file is chosen, or an option is invalid, the upload page is shown again with a clear message (HTTP 400) and nothing crashes.

**Example Execution**

```text
Browser: http://203.252.136.17:60123/
  [ Drop log files here ]  Workers: 2   Chunk size: 4 MB   Top: 5   [Analyze]
Result page: 60,945 lines | 3 files | 2 workers | 0.2 s
  ERROR 5,531 (9.1%)  WARNING 9,066 (15.0%)  INFO 35,929 (59.3%) ...
```

**Outcome**: The report is shown and can be downloaded. Uploaded files are not kept on the server. Only the last 20 reports stay in memory for download.

## 4. System Architecture

### 4.1 Processes and Threads

```text
                     task queue (file, start, end)
[main] ──spawn──▶ [worker 1] ──┐
   │   ──spawn──▶ [worker 2] ──┼──▶ result queue ──▶ [main] merges counts
   │   ──spawn──▶ [worker N] ──┘                      │
   │                                                   ▼
   └── SIGINT / SIGTERM: terminate + join workers   report (screen, .txt, .json)
```

| Process / Thread | Role | Creation / Termination |
|---|---|---|
| main process | Checks input, plans chunks, starts workers, merges results, writes the report, handles signals | Started by the user; exits with the exit code |
| worker 1..N (`multiprocessing.Process`) | Read a chunk of a file, count message types, send a result | Created with `Process.start()` after the tasks are queued; stop when they read the `None` marker; `join()` by main; `terminate()` on Ctrl+C |
| Flask server and request threads (`app.py`) | Receive uploads, save them in a temp folder, call the same `analyze()`, render the pages | Started with `flask --app app run`; one thread per request; temp folder removed at the end of the request |

The number of workers is `min(--workers, number of chunks)`; the default is the CPU count.

### 4.2 IPC and Synchronization

| Where Used | Method | Reason |
|---|---|---|
| main → workers | `multiprocessing.Queue` (task queue) | Workers take tasks when they are free, so fast workers do more work (load balancing). |
| workers → main | `multiprocessing.Queue` (result queue) | Safe way to send small result dictionaries without shared memory. |
| End of work | One `None` marker per worker | Tells each worker to stop. |
| Ctrl+C / kill | Signals SIGINT, SIGTERM (handler in main, workers ignore SIGINT) | Main stops everything in order and cleans up. |
| Report file | Write to temp file + `os.replace` | The report file is either complete or unchanged. |
| Stored reports (website) | Python dict with a `threading.Lock` | Several requests can add reports at the same time; only the last 20 are kept. |
| Shared counters | None | Every worker has its own counters, so no locks are needed. Main merges at the end. |

### 4.3 Data Storage Format

| File / Data | Format (Text / Binary) | Structure |
|---|---|---|
| Input `*.log` | Text (UTF-8, bad bytes replaced) | One record per line, e.g. `2026-12-01 10:00:01 [ERROR] Database timeout after 30s`. The first level word (CRITICAL/FATAL, ERROR, WARNING/WARN, INFO, DEBUG/TRACE) gives the type; case does not matter; lines without a level are counted as "no level". |
| Task (queue message) | Python tuple | `(file_index, path, start_byte, end_byte)` |
| Chunk result (queue message) | Python dict | `{levels: {LEVEL: n}, blank, unclassified, errors: {message: n}, start, end, pid}` |
| Website pages | HTML (Jinja templates + `static/style.css`) | `/` upload form, `/analyze` and `/sample` result page, `/report/<id>.txt|json` downloads |
| `report.txt` | Text | Header, counts per type with percentage, per-file lines, top error messages, warnings |
| `report.json` | JSON | `{generated, workers, chunks, elapsed_seconds, files[], totals{lines, blank, unclassified, levels{}}, top_errors[], warnings[], complete}` |

## 5. Division of Responsibilities

| Team Member | Responsibility |
|---|---|
| Enkhtulga (individual project) | All features: FEAT-01 to FEAT-10 (input check, chunking, workers, counting, merging, report, error handling, signal handling, website, report download), the tests, and the documents. |

## 6. Additional Notes

- Files are cut by bytes. A line belongs to the chunk where it starts, so no line is lost or counted twice at a border (tested with chunk sizes from 1 byte).
- Exit codes: 0 success, 1 finished with warnings, 2 bad usage or no usable file, 130 stopped by Ctrl+C.
- The analyzer uses the standard library only; the website needs Flask.
- Run the website on the course server: `.venv/bin/flask --app app run --host 0.0.0.0 --port <your port>` (no `--debug`).
