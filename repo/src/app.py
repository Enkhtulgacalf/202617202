"""Log Analyzer website (Flask).

Run on the course server (your own port 60000-60999, no --debug):
    .venv/bin/flask --app app run --host 0.0.0.0 --port YOUR_PORT

Pages
    GET  /                 upload form (also: "try sample logs")
    POST /analyze          analyze uploaded files, show the result page
    GET  /sample           analyze generated sample logs
    GET  /report/<id>.txt  download the text report
    GET  /report/<id>.json download the JSON report
"""
import json
import os
import shutil
import tempfile
import threading
import uuid
from collections import OrderedDict

from flask import Flask, Response, abort, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

import log_analyzer as la
import make_sample_logs

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024  # 200 MB per upload
MAX_WORKERS = 4
KEEP_REPORTS = 20  # newest reports kept in memory for download

_reports = OrderedDict()  # id -> report dict
_lock = threading.Lock()


def remember(report):
    rid = uuid.uuid4().hex[:12]
    with _lock:
        _reports[rid] = report
        while len(_reports) > KEEP_REPORTS:
            _reports.popitem(last=False)
    return rid


def parse_options(form):
    """Return (workers, chunk_mb, top, error)."""
    try:
        workers = int(form.get("workers", 2))
        chunk_mb = float(form.get("chunk_mb", 4))
        top = int(form.get("top", 5))
    except ValueError:
        return None, None, None, "Workers, chunk size and top-N must be numbers."
    if not 1 <= workers <= MAX_WORKERS:
        return None, None, None, f"Workers must be between 1 and {MAX_WORKERS}."
    if not 0.001 <= chunk_mb <= 256:
        return None, None, None, "Chunk size must be between 0.001 and 256 MB."
    if not 0 <= top <= 50:
        return None, None, None, "Top-N must be between 0 and 50."
    return workers, int(chunk_mb * 1024 * 1024), top, None


def show(paths, labels, workers, chunk, top):
    try:
        report = la.analyze(paths, workers=workers, chunk_size=chunk, top=top, labels=labels)
    except la.NoUsableInput as exc:
        reasons = []
        for problem in exc.problems:
            for path, label in labels.items():  # show the name the user uploaded
                problem = problem.replace(path, label)
            reasons.append(problem)
        return render_template("index.html", error="No readable log file.", details=reasons), 400
    rid = remember(report)
    return render_template("result.html", r=report, rid=rid, levels=la.LEVELS)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze_upload():
    workers, chunk, top, error = parse_options(request.form)
    if error:
        return render_template("index.html", error=error), 400
    files = [f for f in request.files.getlist("logs") if f.filename]
    if not files:
        return render_template("index.html", error="Choose at least one log file."), 400

    folder = tempfile.mkdtemp(prefix="logs-")
    try:
        paths, labels = [], {}
        for i, f in enumerate(files):
            name = secure_filename(f.filename) or f"upload{i}.log"
            path = os.path.join(folder, f"{i}_{name}")
            f.save(path)
            paths.append(path)
            labels[path] = f.filename
        return show(paths, labels, workers, chunk, top)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@app.route("/sample")
def sample():
    folder = tempfile.mkdtemp(prefix="sample-")
    try:
        for i, name in enumerate(["web.log", "database.log", "worker.log"]):
            make_sample_logs.make_file(os.path.join(folder, name), 20000, seed=i)
        paths = sorted(os.path.join(folder, n) for n in os.listdir(folder))
        labels = {p: "sample/" + os.path.basename(p) for p in paths}
        return show(paths, labels, 2, la.DEFAULT_CHUNK_SIZE, 5)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@app.route("/report/<rid>.<ext>")
def download(rid, ext):
    with _lock:
        report = _reports.get(rid)
    if report is None or ext not in ("txt", "json"):
        abort(404)
    if ext == "txt":
        body, mime = la.format_report(report), "text/plain"
    else:
        body, mime = json.dumps(report, indent=2) + "\n", "application/json"
    return Response(body, mimetype=mime + "; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=log-report.{ext}"})


@app.errorhandler(413)
def too_large(_e):
    return render_template("index.html", error="Upload too large (limit 200 MB)."), 413


@app.errorhandler(404)
def not_found(_e):
    return redirect(url_for("index"))
