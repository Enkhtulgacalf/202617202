import json
import os
import signal
import subprocess
import sys
import time

import pytest

import log_analyzer as la

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SCRIPT = os.path.join(HERE, "log_analyzer.py")

SMALL = (
    "2026-12-01 10:00:00 [INFO] started\n"
    "2026-12-01 10:00:01 [ERROR] Database timeout after 30s\n"
    "2026-12-01 10:00:02 [ERROR] Database timeout after 45s\n"
    "2026-12-01 10:00:03 [WARNING] disk 91%\n"
    "\n"
    "continuation line without level\n"
    "2026-12-01 10:00:04 [debug] lower case\n"
    "2026-12-01 10:00:05 FATAL out of memory\n"
)


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_classify_line():
    assert la.classify_line("x [WARN] y")[0] == "WARNING"
    assert la.classify_line("fatal: boom")[0] == "CRITICAL"
    assert la.classify_line("nothing here")[0] is None
    # only the first level word counts
    assert la.classify_line("INFO retry after ERROR")[0] == "INFO"


def test_basic_counts(tmp_path):
    report = la.analyze([write(tmp_path, "a.log", SMALL)], workers=1)
    lv = report["totals"]["levels"]
    assert lv == {"CRITICAL": 1, "ERROR": 2, "WARNING": 1, "INFO": 1, "DEBUG": 1}
    assert report["totals"]["blank"] == 1
    assert report["totals"]["unclassified"] == 1
    assert report["top_errors"][0] == {"message": "Database timeout after #s", "count": 2}


@pytest.mark.parametrize("chunk", [1, 7, 50, 64, 10_000])
def test_chunk_borders_never_lose_or_duplicate_lines(tmp_path, chunk):
    text = SMALL * 20 + "last line no newline [ERROR] x"
    path = write(tmp_path, "a.log", text)
    expected = la.analyze([path], workers=1, chunk_size=10_000_000)["totals"]
    got = la.analyze([path], workers=2, chunk_size=chunk)["totals"]
    assert got == expected


def test_many_workers_same_result_as_one(tmp_path):
    path = write(tmp_path, "big.log", SMALL * 2000)
    one = la.analyze([path], workers=1, chunk_size=4096)["totals"]
    four = la.analyze([path], workers=4, chunk_size=4096)["totals"]
    assert one == four
    assert one["levels"]["ERROR"] == 4000


def test_directory_and_multiple_files(tmp_path):
    write(tmp_path, "a.log", SMALL)
    write(tmp_path, "b.log", SMALL)
    write(tmp_path, "notes.txt", SMALL)  # ignored: not .log
    report = la.analyze([str(tmp_path)], workers=2)
    assert len(report["files"]) == 2
    assert report["totals"]["levels"]["ERROR"] == 4


def test_empty_file(tmp_path):
    report = la.analyze([write(tmp_path, "e.log", "")], workers=2)
    assert report["totals"]["lines"] == 0 and report["complete"]


# ---- exception cases ------------------------------------------------------


def test_missing_file_only_input_exit_code_2(tmp_path):
    proc = subprocess.run([sys.executable, SCRIPT, str(tmp_path / "nope.log")],
                          capture_output=True, text=True)
    assert proc.returncode == la.EXIT_USAGE
    assert "file not found" in proc.stderr


def test_missing_file_plus_good_file_is_partial(tmp_path):
    good = write(tmp_path, "a.log", SMALL)
    proc = subprocess.run([sys.executable, SCRIPT, good, str(tmp_path / "nope.log")],
                          capture_output=True, text=True)
    assert proc.returncode == la.EXIT_PARTIAL
    assert "ERROR" in proc.stdout and "file not found" in proc.stdout


def test_binary_file_rejected(tmp_path):
    path = tmp_path / "x.log"
    path.write_bytes(b"\x00\x01\x02binary")
    with pytest.raises(la.NoUsableInput) as err:
        la.analyze([str(path)])
    assert "binary" in err.value.problems[0]


def test_invalid_options_exit_code_2():
    for args in (["--workers", "0", "x"], ["--workers", "abc", "x"], []):
        proc = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)
        assert proc.returncode == 2


def test_invalid_utf8_does_not_crash(tmp_path):
    path = tmp_path / "bad.log"
    path.write_bytes(b"[ERROR] caf\xe9 broke\n[INFO] ok\n")
    report = la.analyze([str(path)], workers=1)
    assert report["totals"]["levels"]["ERROR"] == 1


def test_unreadable_chunk_reported_not_fatal(tmp_path, monkeypatch):
    path = write(tmp_path, "a.log", SMALL)
    # run the worker function in-process with a failing chunk reader
    import queue as q
    tasks, results = q.Queue(), q.Queue()
    tasks.put((0, str(tmp_path / "gone.log"), 0, 10))
    tasks.put(None)
    la.worker_main.__globals__["signal"].signal  # signal module available
    monkeypatch.setattr(la.signal, "signal", lambda *a, **k: None)
    la.worker_main(tasks, results)
    kind, payload = results.get()
    assert kind == "error" and "FileNotFoundError" in payload["message"]


def test_report_files_written(tmp_path):
    path = write(tmp_path, "a.log", SMALL)
    out, js = tmp_path / "r.txt", tmp_path / "r.json"
    code = la.main([path, "-o", str(out), "--json", str(js), "-q", "-w", "1"])
    assert code == 0
    assert "Summary Report" in out.read_text(encoding="utf-8")
    assert json.loads(js.read_text())["totals"]["levels"]["ERROR"] == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_ctrl_c_stops_cleanly_and_writes_no_report(tmp_path):
    path = write(tmp_path, "huge.log", SMALL * 150_000)
    out = tmp_path / "r.txt"
    proc = subprocess.Popen(
        [sys.executable, SCRIPT, path, "-o", str(out), "--chunk-size", "20000", "-w", "2"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    if proc.poll() is not None:
        pytest.skip("finished before the signal was sent (fast machine)")
    proc.send_signal(signal.SIGINT)
    _, err = proc.communicate(timeout=20)
    assert proc.returncode == 130
    assert "Interrupted" in err
    assert not out.exists()
    assert not list(tmp_path.glob(".report-*"))
