"""Tests for ICHTriageLib.dicomweb, run outside Slicer with plain pytest."""

import http.server
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from ICHTriageLib import dicomweb

FIXTURES = Path(__file__).parent / "fixtures"
ONE_STUDY = (FIXTURES / "qido_studies_one.json").read_bytes()


# --- URLs -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://pacs/dcm4chee-arc/aets/DCM4CHEE/rs", "http://pacs/dcm4chee-arc/aets/DCM4CHEE/rs"),
        ("  http://pacs:8080/dcm4chee-arc/aets/DCM4CHEE/rs/ ", "http://pacs:8080/dcm4chee-arc/aets/DCM4CHEE/rs"),
        ("HTTPS://pacs.example.org/dicom-web", "https://pacs.example.org/dicom-web"),
        ("http://[::1]:8042/dicom-web", "http://[::1]:8042/dicom-web"),
        ("", ""),
        ("   ", ""),
        (None, ""),
    ],
)
def test_normalize_dicomweb_url(raw, expected):
    assert dicomweb.normalize_dicomweb_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "pacs:8080/rs",
        "dicom://pacs:11112",
        "http://",
        "http://:8080/rs",
        "http://pacs:99999/rs",
        "http://pacs/rs?x=1",
        "http://pacs/rs#studies",
        "http://admin:secret@pacs/rs",
    ],
)
def test_normalize_dicomweb_url_rejects_bad_urls(raw):
    with pytest.raises(dicomweb.UrlError, match="PACS DICOMweb URL"):
        dicomweb.normalize_dicomweb_url(raw)


# --- Parsing QIDO-RS results --------------------------------------------------


def test_parse_qido_studies_counts_studies():
    assert dicomweb.parse_qido_studies(json.loads(ONE_STUDY)) == 1
    assert dicomweb.parse_qido_studies([]) == 0


@pytest.mark.parametrize("payload", [{}, "ok", None, 42, [1], [[]]])
def test_parse_qido_studies_rejects_non_arrays_of_objects(payload):
    with pytest.raises(dicomweb.DicomWebFormatError):
        dicomweb.parse_qido_studies(payload)


@pytest.mark.parametrize(
    "uid",
    [None, {"vr": "UI"}, {"vr": "UI", "Value": []}, {"vr": "LO", "Value": ["1.2.3"]}, "1.2.3"],
)
def test_parse_qido_studies_needs_a_study_uid(uid):
    study = json.loads(ONE_STUDY)[0]
    if uid is None:
        del study[dicomweb.STUDY_INSTANCE_UID_TAG]
    else:
        study[dicomweb.STUDY_INSTANCE_UID_TAG] = uid
    with pytest.raises(dicomweb.DicomWebFormatError, match="0020000D"):
        dicomweb.parse_qido_studies([study])


def test_format_result_shows_no_patient_data():
    found = dicomweb.format_result(dicomweb.QidoCheckResult("http://pacs/rs", 200, 1))
    empty = dicomweb.format_result(dicomweb.QidoCheckResult("http://pacs/rs", 204, 0))
    assert found == "Connected to the PACS: QIDO-RS search answered with at least one study (HTTP 200)."
    assert empty == "Connected to the PACS: QIDO-RS search answered, no studies yet (HTTP 204)."


# --- check_qido against a local HTTP server -----------------------------------


class _Handler(http.server.BaseHTTPRequestHandler):
    # Set per test: (status, content type or None, body bytes, delay seconds)
    reply = (200, dicomweb.DICOM_JSON, b"[]", 0.0)
    requests = []

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("Accept")))
        status, content_type, body, delay = type(self).reply
        if delay:
            time.sleep(delay)
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if status != 204:
            self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def pacs():
    _Handler.requests = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/dcm4chee-arc/aets/DCM4CHEE/rs"
    httpd.shutdown()
    httpd.server_close()


def _reply(status=200, body=b"[]", content_type=dicomweb.DICOM_JSON, delay=0.0):
    _Handler.reply = (status, content_type, body, delay)


def test_check_qido_sends_a_one_study_search(pacs):
    _reply(body=ONE_STUDY)
    result = dicomweb.check_qido(pacs + "/")
    assert _Handler.requests == [("/dcm4chee-arc/aets/DCM4CHEE/rs/studies?limit=1", dicomweb.DICOM_JSON)]
    assert result == dicomweb.QidoCheckResult(pacs, 200, 1)


def test_check_qido_accepts_application_json(pacs):
    _reply(body=ONE_STUDY, content_type="application/json; charset=utf-8")
    assert dicomweb.check_qido(pacs).studies_returned == 1


def test_check_qido_no_content_means_no_studies(pacs):
    _reply(status=204, content_type=None, body=b"")
    assert dicomweb.check_qido(pacs) == dicomweb.QidoCheckResult(pacs, 204, 0)


def test_check_qido_empty_array_means_no_studies(pacs):
    _reply(body=b"[]")
    assert dicomweb.check_qido(pacs).studies_returned == 0


def test_check_qido_needs_a_url():
    with pytest.raises(dicomweb.UrlError, match="empty"):
        dicomweb.check_qido("")


def test_check_qido_rejects_bad_url_before_connecting():
    with pytest.raises(dicomweb.UrlError):
        dicomweb.check_qido("pacs:8080/rs")


@pytest.mark.parametrize(
    ("status", "match"),
    [
        (401, "requires authentication"),
        (403, "requires authentication"),
        (404, "HTTP 404"),
        (406, "HTTP 406"),
        (500, "HTTP 500"),
    ],
)
def test_check_qido_reports_http_errors(pacs, status, match):
    _reply(status=status, body=b"error", content_type="text/plain")
    with pytest.raises(dicomweb.DicomWebServerError, match=match):
        dicomweb.check_qido(pacs)


def test_check_qido_rejects_an_html_page(pacs):
    # For example the OHIF page when the URL is the PACS web root instead of the DICOMweb root.
    _reply(body=b"<!doctype html><html></html>", content_type="text/html")
    with pytest.raises(dicomweb.DicomWebFormatError, match="DICOMweb root"):
        dicomweb.check_qido(pacs)


def test_check_qido_rejects_invalid_json(pacs):
    _reply(body=b"[{")
    with pytest.raises(dicomweb.DicomWebFormatError, match="valid JSON"):
        dicomweb.check_qido(pacs)


def test_check_qido_rejects_other_json(pacs):
    _reply(body=b'{"status": "ok"}')
    with pytest.raises(dicomweb.DicomWebFormatError, match="array"):
        dicomweb.check_qido(pacs)


def test_check_qido_times_out(pacs):
    _reply(body=ONE_STUDY, delay=2.0)
    start = time.monotonic()
    with pytest.raises(dicomweb.DicomWebConnectionError, match="No answer"):
        dicomweb.check_qido(pacs, timeout=0.5)
    assert time.monotonic() - start < 1.9


def _unused_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_check_qido_reports_connection_refused():
    start = time.monotonic()
    with pytest.raises(dicomweb.DicomWebConnectionError, match="connection refused"):
        dicomweb.check_qido(f"http://127.0.0.1:{_unused_port()}/rs", timeout=5)
    assert time.monotonic() - start < 5


def test_check_qido_reports_unknown_host():
    with pytest.raises(dicomweb.DicomWebConnectionError):
        dicomweb.check_qido("http://pacs.invalid/dcm4chee-arc/aets/DCM4CHEE/rs", timeout=5)


# --- Study and series search ------------------------------------------------------


def _study(uid, date, time_="120000", name="CTICH^054"):
    return {
        "0020000D": {"vr": "UI", "Value": [uid]},
        "00080020": {"vr": "DA", "Value": [date]},
        "00080030": {"vr": "TM", "Value": [time_]},
        "00080050": {"vr": "SH", "Value": ["CTICH054"]},
        "00100010": {"vr": "PN", "Value": [{"Alphabetic": name}]},
        "00080061": {"vr": "CS", "Value": ["CT", "SEG"]},
    }


def test_search_studies_asks_for_the_fields_and_sorts_newest_first(pacs):
    older, newer = _study("2.25.1", "20261130"), _study("2.25.2", "20261201", name="CTICH^070")
    _reply(body=json.dumps([older, newer]).encode())
    studies = dicomweb.search_studies(pacs, limit=20)
    path = _Handler.requests[0][0]
    assert path.startswith("/dcm4chee-arc/aets/DCM4CHEE/rs/studies?limit=20&orderby=-StudyDate")
    assert "includefield=00100010" in path and "includefield=00080061" in path
    assert [s.study_uid for s in studies] == ["2.25.2", "2.25.1"]
    assert studies[0].patient_name == "CTICH^070"
    assert studies[0].modalities == ("CT", "SEG")


def test_search_studies_no_content_is_an_empty_list(pacs):
    _reply(status=204, content_type=None, body=b"")
    assert dicomweb.search_studies(pacs) == []


def test_parse_studies_tolerates_missing_fields():
    (study,) = dicomweb.parse_studies([{"0020000D": {"vr": "UI", "Value": ["2.25.9"]}, "00080020": {"vr": "DA"}}])
    assert study == dicomweb.StudySummary(study_uid="2.25.9")


def test_search_series_of_one_study(pacs):
    body = [
        {"0020000E": {"vr": "UI", "Value": ["2.25.10"]}, "00080060": {"vr": "CS", "Value": ["CT"]},
         "00200011": {"vr": "IS", "Value": [1]}, "00201209": {"vr": "IS", "Value": [33]}},
        {"0020000E": {"vr": "UI", "Value": ["2.25.11"]}, "00080060": {"vr": "CS", "Value": ["SEG"]},
         "00200011": {"vr": "IS", "Value": ["900"]}, "00080070": {"vr": "LO", "Value": ["medical-ai"]},
         "0008103E": {"vr": "LO", "Value": ["AI hemorrhage v1"]}},
    ]
    _reply(body=json.dumps(body).encode())
    series = dicomweb.search_series(pacs, "2.25.1")
    assert _Handler.requests[0][0].startswith("/dcm4chee-arc/aets/DCM4CHEE/rs/studies/2.25.1/series?includefield=")
    assert series[0] == dicomweb.SeriesSummary("2.25.10", "CT", 1, "", "", 33)
    assert (series[1].number, series[1].manufacturer) == (900, "medical-ai")


def test_parse_series_needs_a_series_uid():
    with pytest.raises(dicomweb.DicomWebFormatError, match="0020000E"):
        dicomweb.parse_series([{"00080060": {"vr": "CS", "Value": ["CT"]}}])


# --- STOW-RS ------------------------------------------------------------------------------


class _StowHandler(http.server.BaseHTTPRequestHandler):
    received = []
    status = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).received.append((self.path, self.headers["Content-Type"], body))
        self.send_response(type(self).status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format, *args):
        pass


@pytest.fixture
def stow():
    _StowHandler.received, _StowHandler.status = [], 200
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StowHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/rs"
    httpd.shutdown()
    httpd.server_close()


def test_store_instances_posts_multipart_related(stow):
    assert dicomweb.store_instances(stow, [b"DICM-one", b"DICM-two"]) == 200
    path, content_type, body = _StowHandler.received[0]
    assert path == "/rs/studies"
    assert content_type.startswith('multipart/related; type="application/dicom"; boundary=')
    boundary = content_type.split("boundary=")[1].encode()
    parts = [p for p in body.split(b"--" + boundary) if p.strip(b"-\r\n")]
    assert [p.split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n") for p in parts] == [b"DICM-one", b"DICM-two"]


def test_store_instances_reports_a_refusal(stow):
    _StowHandler.status = 409
    with pytest.raises(dicomweb.DicomWebServerError, match="409"):
        dicomweb.store_instances(stow, [b"DICM"])
