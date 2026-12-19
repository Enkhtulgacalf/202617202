#!/usr/bin/env python3
"""Create sample log files for trying the analyzer.

    python make_sample_logs.py            # writes ./sample_logs/
    python make_sample_logs.py out_dir 50000
"""
import os
import random
import sys
from datetime import datetime, timedelta

LEVELS = ["INFO"] * 60 + ["DEBUG"] * 15 + ["WARNING"] * 15 + ["ERROR"] * 9 + ["CRITICAL"]
MESSAGES = {
    "INFO": ["User {n} logged in", "Request {n} served in {n}ms", "Cache refreshed"],
    "DEBUG": ["Query plan {n} selected", "Heartbeat {n}"],
    "WARNING": ["Disk usage at {n}%", "Slow response from API ({n}ms)"],
    "ERROR": ["Database timeout after {n}s", "Payment {n} failed", "File not found: /data/{n}.csv"],
    "CRITICAL": ["Out of memory", "Service crashed with code {n}"],
}


def make_file(path, lines, seed):
    rng = random.Random(seed)
    when = datetime(2026, 12, 1)
    with open(path, "w", encoding="utf-8") as out:
        for _ in range(lines):
            when += timedelta(seconds=rng.randint(0, 3))
            level = rng.choice(LEVELS)
            text = rng.choice(MESSAGES[level]).replace("{n}", str(rng.randint(1, 999)))
            out.write(f"{when:%Y-%m-%d %H:%M:%S} [{level}] {text}\n")
            if rng.random() < 0.01:
                out.write("    at traceback line (no level)\n")
            if rng.random() < 0.005:
                out.write("\n")


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "sample_logs"
    lines = int(sys.argv[2]) if len(sys.argv) > 2 else 20000
    os.makedirs(folder, exist_ok=True)
    for i, name in enumerate(["web.log", "database.log", "worker.log"]):
        make_file(os.path.join(folder, name), lines, seed=i)
    print(f"Wrote 3 sample logs to {folder}/")


if __name__ == "__main__":
    main()
