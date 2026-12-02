"""Minimal DICOMweb client: URL checks and a QIDO-RS connection check against the PACS.

The check is ``GET {root}/studies?limit=1`` with ``Accept: application/dicom+json``
(DICOM PS3.18, Search Transaction; the response body follows the JSON model of
PS3.18 Annex F). The behaviour was checked in the dcm4chee-arc-light source at
tag 5.35.2, the PACS version in staging (``QidoRS.java``):

- 200 with a JSON array of matching studies;
- 204 No Content when nothing matches;
- 406 Not Acceptable when the Accept header has no JSON, XML or CSV type.

Only the standard library is used, so this module runs inside Slicer and under
pytest without extra packages. Response bodies may hold patient data: they are
counted and checked for shape, never logged or shown.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass

DEFAULT_TIMEOUT_SECONDS = 5.0
DICOM_JSON = "application/dicom+json"
STUDY_INSTANCE_UID_TAG = "0020000D"
EXAMPLE_DCM4CHEE_ROOT = "http://<pacs-host>/dcm4chee-arc/aets/DCM4CHEE/rs"

# One study in DICOM JSON is a few kB; limit=1 never needs more than this.
_MAX_RESPONSE_BYTES = 5 * 1024 * 1024


class UrlError(ValueError):
    """A URL typed by the user is not usable."""


class DicomWebError(Exception):
    """Base class for errors talking to a DICOMweb server.

    The message is meant to be shown to the user as is.
    """


class DicomWebConnectionError(DicomWebError):
    """The server could not be reached, or did not answer in time."""


class DicomWebServerError(DicomWebError):
    """The server answered with an HTTP error status."""


class DicomWebFormatError(DicomWebError):
    """The server answered, but not with a QIDO-RS study search result."""


@dataclass(frozen=True)
class QidoCheckResult:
    base_url: str
    status: int
    studies_returned: int


def normalize_dicomweb_url(url: str | None, what: str = "PACS DICOMweb URL") -> str:
    """Check a DICOMweb root URL (or another service root) and return it without a trailing slash.

    An empty value is allowed (the setting is optional) and returns ``""``.
    Raises ``UrlError`` for anything that is not a plain http(s) URL.
    """
    text = (url or "").strip()
    if not text:
        return ""
    parts = urllib.parse.urlsplit(text)
    if parts.scheme not in ("http", "https"):
        raise UrlError(f"{what} must start with http:// or https:// (got {text!r}).")
    if not parts.hostname:
        raise UrlError(f"{what} has no host name (got {text!r}).")
    if parts.username or parts.password:
        raise UrlError(f"{what} must not contain a user name or password.")
    if parts.query or parts.fragment:
        raise UrlError(f"{what} must not contain a query string or a fragment (got {text!r}).")
    try:
        parts.port
    except ValueError:
        raise UrlError(f"{what} has an invalid port (got {text!r}).") from None
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def parse_qido_studies(data: object) -> int:
    """Check a decoded QIDO-RS study search result and return how many studies it holds.

    Raises ``DicomWebFormatError`` when it is not a DICOM JSON array of studies.
    """
    if not isinstance(data, list):
        raise DicomWebFormatError("The QIDO-RS response is not a DICOM JSON array.")
    for item in data:
        if not isinstance(item, dict):
            raise DicomWebFormatError("The QIDO-RS response holds an entry that is not a DICOM JSON object.")
        uid = item.get(STUDY_INSTANCE_UID_TAG)
        if not isinstance(uid, dict) or uid.get("vr") != "UI" or not uid.get("Value"):
            raise DicomWebFormatError(
                "The QIDO-RS response holds a study without a Study Instance UID (0020000D)."
            )
    return len(data)


def _is_timeout(error: BaseException) -> bool:
    return isinstance(error, (TimeoutError, socket.timeout))


def _base(base_url: str | None) -> str:
    base = normalize_dicomweb_url(base_url)
    if not base:
        raise UrlError("PACS DICOMweb URL is empty. Set it first.")
    return base


def check_qido(base_url: str | None, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> QidoCheckResult:
    """Run ``GET {base_url}/studies?limit=1`` and check the answer.

    Raises ``UrlError`` for an empty or bad URL and a ``DicomWebError``
    subclass for every other failure, each with a message meant for the user.
    """
    base = _base(base_url)
    status, data = _get_json(base, "/studies?limit=1", timeout)
    if status == 204:
        return QidoCheckResult(base_url=base, status=status, studies_returned=0)
    return QidoCheckResult(base_url=base, status=status, studies_returned=parse_qido_studies(data))


def _get_json(base: str, path: str, timeout: float) -> tuple[int, object]:
    """GET a DICOM JSON resource under the DICOMweb root; (204, None) when nothing matches.

    No system proxy and no credentials (the PACS has no login yet, D9).
    """
    request = urllib.request.Request(base + path, headers={"Accept": DICOM_JSON}, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            content_type = response.headers.get_content_type()
            body = response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise DicomWebServerError(
                f"The PACS at {base} requires authentication (HTTP {error.code}). "
                "The module does not log in yet (OIDC with PKCE is planned, D9 and D10)."
            ) from None
        if error.code == 404:
            raise DicomWebServerError(
                f"{base}/studies was not found (HTTP 404). Check the DICOMweb root, "
                f"for example {EXAMPLE_DCM4CHEE_ROOT}."
            ) from None
        if error.code == 406:
            raise DicomWebServerError(
                f"The server at {base} does not return {DICOM_JSON} (HTTP 406). Is it a DICOMweb server?"
            ) from None
        raise DicomWebServerError(
            f"The PACS at {base} answered HTTP {error.code} {error.reason} to a QIDO-RS study search."
        ) from None
    except urllib.error.URLError as error:
        reason = error.reason
        if _is_timeout(reason):
            message = f"No answer from {base} within {timeout:g} s. Is the PACS running and reachable?"
        elif isinstance(reason, ConnectionRefusedError):
            message = f"Cannot connect to {base}: connection refused. Is the PACS running and the port right?"
        elif isinstance(reason, socket.gaierror):
            message = f"Cannot resolve the host name in {base}."
        else:
            message = f"Cannot connect to {base}: {reason}."
        raise DicomWebConnectionError(message) from None
    except OSError as error:
        if _is_timeout(error):
            message = f"No answer from {base} within {timeout:g} s. Is the PACS running and reachable?"
        else:
            message = f"Connection to {base} failed: {error}."
        raise DicomWebConnectionError(message) from None

    if status == 204:
        return status, None
    if len(body) > _MAX_RESPONSE_BYTES:
        raise DicomWebFormatError(f"The QIDO-RS response from {base} is too large.")
    if content_type not in (DICOM_JSON, "application/json"):
        raise DicomWebFormatError(
            f"The server at {base} answered with {content_type}, not DICOM JSON. "
            f"The URL should be the DICOMweb root, for example {EXAMPLE_DCM4CHEE_ROOT}."
        )
    try:
        return status, json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DicomWebFormatError(f"The server at {base} did not answer the search with valid JSON.") from None


# --- Study and series search --------------------------------------------------

STUDY_FIELDS = {
    "study_uid": "0020000D",
    "study_date": "00080020",
    "study_time": "00080030",
    "accession": "00080050",
    "description": "00081030",
    "patient_name": "00100010",
    "patient_id": "00100020",
    "modalities": "00080061",
}
SERIES_FIELDS = {
    "series_uid": "0020000E",
    "modality": "00080060",
    "number": "00200011",
    "description": "0008103E",
    "manufacturer": "00080070",
    "instances": "00201209",
}


@dataclass(frozen=True)
class StudySummary:
    study_uid: str
    study_date: str = ""
    study_time: str = ""
    accession: str = ""
    description: str = ""
    patient_name: str = ""
    patient_id: str = ""
    modalities: tuple[str, ...] = ()


@dataclass(frozen=True)
class SeriesSummary:
    series_uid: str
    modality: str = ""
    number: int | None = None
    description: str = ""
    manufacturer: str = ""
    instances: int | None = None


def _values(item: dict, tag: str) -> list:
    element = item.get(tag)
    if not isinstance(element, dict):
        return []
    values = element.get("Value") or []
    if element.get("vr") == "PN":
        return [v.get("Alphabetic", "") if isinstance(v, dict) else str(v) for v in values]
    return values


def _text(item: dict, tag: str) -> str:
    values = _values(item, tag)
    return str(values[0]) if values else ""


def _number(item: dict, tag: str) -> int | None:
    values = _values(item, tag)
    try:
        return int(values[0]) if values else None
    except (TypeError, ValueError):
        return None


def parse_studies(data: object) -> list[StudySummary]:
    parse_qido_studies(data)
    return [
        StudySummary(
            study_uid=_text(item, STUDY_FIELDS["study_uid"]),
            study_date=_text(item, STUDY_FIELDS["study_date"]),
            study_time=_text(item, STUDY_FIELDS["study_time"]),
            accession=_text(item, STUDY_FIELDS["accession"]),
            description=_text(item, STUDY_FIELDS["description"]),
            patient_name=_text(item, STUDY_FIELDS["patient_name"]),
            patient_id=_text(item, STUDY_FIELDS["patient_id"]),
            modalities=tuple(str(v) for v in _values(item, STUDY_FIELDS["modalities"])),
        )
        for item in data
    ]


def parse_series(data: object) -> list[SeriesSummary]:
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise DicomWebFormatError("The QIDO-RS series search did not return a DICOM JSON array.")
    series = []
    for item in data:
        uid = _text(item, SERIES_FIELDS["series_uid"])
        if not uid:
            raise DicomWebFormatError("The QIDO-RS response holds a series without a Series Instance UID (0020000E).")
        series.append(
            SeriesSummary(
                series_uid=uid,
                modality=_text(item, SERIES_FIELDS["modality"]),
                number=_number(item, SERIES_FIELDS["number"]),
                description=_text(item, SERIES_FIELDS["description"]),
                manufacturer=_text(item, SERIES_FIELDS["manufacturer"]),
                instances=_number(item, SERIES_FIELDS["instances"]),
            )
        )
    return series


def search_studies(base_url: str | None, limit: int = 50, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> list[StudySummary]:
    """Newest studies first. ``orderby`` is a dcm4chee extension; other servers may ignore it."""
    base = _base(base_url)
    query = urllib.parse.urlencode(
        [("limit", str(limit)), ("orderby", "-StudyDate"), ("orderby", "-StudyTime")]
        + [("includefield", tag) for tag in STUDY_FIELDS.values()]
    )
    status, data = _get_json(base, "/studies?" + query, timeout)
    studies = [] if status == 204 else parse_studies(data)
    return sorted(studies, key=lambda s: (s.study_date, s.study_time), reverse=True)


def store_instances(base_url: str | None, instances: list[bytes], timeout: float = 30.0) -> int:
    """STOW-RS: POST the DICOM files (Part 10 bytes) to ``{root}/studies``. Returns the HTTP status (200 or 202)."""
    base = _base(base_url)
    boundary = "ich-triage-" + uuid.uuid4().hex
    body = b"".join(b"--" + boundary.encode() + b"\r\nContent-Type: application/dicom\r\n\r\n" + data + b"\r\n" for data in instances)
    body += b"--" + boundary.encode() + b"--\r\n"
    request = urllib.request.Request(
        base + "/studies", data=body, method="POST",
        headers={"Content-Type": f'multipart/related; type="application/dicom"; boundary={boundary}', "Accept": DICOM_JSON})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        raise DicomWebServerError(f"The PACS at {base} refused the stored SEG (HTTP {error.code} {error.reason}).") from None
    except (urllib.error.URLError, OSError) as error:
        raise DicomWebConnectionError(f"Cannot store to {base}: {getattr(error, 'reason', error)}.") from None


def search_series(base_url: str | None, study_uid: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> list[SeriesSummary]:
    base = _base(base_url)
    query = urllib.parse.urlencode([("includefield", tag) for tag in SERIES_FIELDS.values()])
    status, data = _get_json(base, f"/studies/{urllib.parse.quote(study_uid, safe='')}/series?{query}", timeout)
    return [] if status == 204 else parse_series(data)


def format_result(result: QidoCheckResult) -> str:
    """One-line summary for the module panel. Shows no patient data."""
    if result.studies_returned:
        return f"Connected to the PACS: QIDO-RS search answered with at least one study (HTTP {result.status})."
    return f"Connected to the PACS: QIDO-RS search answered, no studies yet (HTTP {result.status})."
