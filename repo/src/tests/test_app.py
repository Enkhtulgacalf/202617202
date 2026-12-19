import io
import re

import pytest

import app as website


@pytest.fixture
def client():
    return website.app.test_client()


def post(client, data, **form):
    body = {"workers": "1", "chunk_mb": "4", "top": "3", **form}
    if data is not None:
        body["logs"] = (io.BytesIO(data), "a.log")
    return client.post("/analyze", data=body, content_type="multipart/form-data")


def test_home_page(client):
    r = client.get("/")
    assert r.status_code == 200 and b"Analyze your log files" in r.data


def test_upload_shows_report_and_downloads(client):
    r = post(client, b"[ERROR] x 1\n[ERROR] x 2\n[INFO] ok\n")
    assert r.status_code == 200 and b"Summary report" in r.data and b"x #" in r.data
    rid = re.search(rb"/report/(\w+)\.txt", r.data).group(1).decode()
    assert b"Summary Report" in client.get(f"/report/{rid}.txt").data
    assert client.get(f"/report/{rid}.json").json["totals"]["levels"]["ERROR"] == 2


def test_sample_logs(client):
    r = client.get("/sample")
    assert r.status_code == 200 and b"60,945" in r.data


def test_binary_upload_rejected(client):
    r = post(client, b"\x00\x01\x02")
    assert r.status_code == 400 and b"binary" in r.data


def test_no_file_and_bad_options(client):
    assert post(client, None).status_code == 400
    assert post(client, b"[INFO] x\n", workers="9").status_code == 400
    assert post(client, b"[INFO] x\n", workers="abc").status_code == 400


def test_error_shows_uploaded_file_name(client):
    r = client.post("/analyze", data={"workers": "1", "chunk_mb": "4", "top": "3",
                    "logs": (io.BytesIO(b"\x00\x01"), "my photo.jpg")},
                    content_type="multipart/form-data")
    assert b"my photo.jpg: does not look like" in r.data
    assert b"0_my_photo" not in r.data
