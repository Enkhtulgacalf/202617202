# Concurrent Log File Analyzer

A Python website (Flask) that reads log files, divides the work among several worker processes,
counts the message types (CRITICAL, ERROR, WARNING, INFO, DEBUG), and shows one summary report with
the most frequent error messages. It handles missing files, invalid input and Ctrl+C without crashing.
The same analyzer also works from the command line.

- Author: Enkhtulga (202617202)
- Repository: https://github.com/Enkhtulgacalf/202617202
- Demo videos (YouTube, unlisted):
  1. Normal run and result verification: https://youtu.be/KU4lqjTNkKo
  2. Concurrent processing: https://youtu.be/8gItp2hFcDs
  3. Invalid input: https://youtu.be/zKDsAmTZJtU
  4. Interruption during execution (Ctrl+C): https://youtu.be/bEaUun9oDSA

## Runtime environment
- Python 3.10 or newer (developed and tested with Python 3.13)
- Flask 3.x (website) and pytest (tests). The analyzer itself uses only the standard library.
- **No database is used**, so there is no schema, seed data or `.env` file.

## How to run
```bash
git clone https://github.com/Enkhtulgacalf/202617202.git
cd 202617202/src
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/flask --app app run --host 0.0.0.0 --port 60123
```
Open `http://localhost:60123` (on the course server: `http://203.252.136.17:60123`, with your own port
between 60000 and 60999; do not use `--debug`). Upload log files or click **Try with sample logs**.

Create sample log files for testing (they are generated, not real data):
```bash
cd src
python3 make_sample_logs.py            # writes sample_logs/web.log, database.log, worker.log
```

## Demo situations
Run these from the `src` folder.

1. **Normal run and result verification** ([video](https://youtu.be/KU4lqjTNkKo))
   ```bash
   python3 make_sample_logs.py
   python3 log_analyzer.py sample_logs -w 2 -o report.txt --json report.json
   echo $?                      # 0
   ```
   The summary shows 60,945 lines; the five counts add up to the non-blank lines. Check that the result
   does not depend on the number of workers or the chunk size:
   ```bash
   python3 log_analyzer.py sample_logs -w 1 --chunk-size 100000 -q --json /tmp/a.json
   python3 log_analyzer.py sample_logs -w 4 --chunk-size 7777   -q --json /tmp/b.json
   python3 -c "import json; a=json.load(open('/tmp/a.json'))['totals']; b=json.load(open('/tmp/b.json'))['totals']; print(a==b)"   # True
   ```
   In the website: open the page, upload the three files, click **Analyze**.

2. **Concurrent processing** ([video](https://youtu.be/8gItp2hFcDs)) (several workers, many chunks)
   ```bash
   python3 make_sample_logs.py big_logs 300000
   python3 log_analyzer.py big_logs -w 4 -o r.txt      # "4 worker(s), N chunk(s)" in the report
   ```

3. **Invalid input** ([video](https://youtu.be/zKDsAmTZJtU))
   ```bash
   python3 log_analyzer.py nope.log                       # error message, exit code 2
   python3 log_analyzer.py sample_logs/web.log nope.log   # warning at the end, exit code 1
   python3 log_analyzer.py sample_logs --workers 0        # invalid option, exit code 2
   ```
   In the website: upload a picture (`.jpg`) or click **Analyze** without a file. A clear error message is shown.

4. **Interruption during execution** ([video](https://youtu.be/bEaUun9oDSA))
   ```bash
   python3 log_analyzer.py big_logs -o r2.txt             # press Ctrl+C while it runs
   echo $?                                                # 130
   ls r2.txt                                              # No such file: no half-written report
   ```
   All worker processes are stopped. If it finishes before you press Ctrl+C, create a bigger set
   (`python3 make_sample_logs.py big_logs 1000000`).

## Tests
```bash
cd src
.venv/bin/python -m pytest -q tests      # 24 tests
```

## Repository layout
| Path | Content |
|---|---|
| `src/` | application code (`log_analyzer.py`, `app.py`, `make_sample_logs.py`, `templates/`, `static/`, `tests/`, `requirements.txt`) |
| `docs/` | user scenario (`.md`), spec (`.xlsx`), final report (`.tex`, `.pdf`) and the figures used in the report |
| `slides/` | presentation slides (PDF) |
