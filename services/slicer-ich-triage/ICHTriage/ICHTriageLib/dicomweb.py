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


def normalize_dicomweb_url(url: str | None) -> str:
    """Check a DICOMweb root URL and return it without a trailing slash.

    An empty value is allowed (the setting is optional) and returns ``""``.
    Raises ``UrlError`` for anything that is not a plain http(s) URL.
    """
    text = (url or "").strip()
    if not text:
        return ""
    parts = urllib.parse.urlsplit(text)
    what = "PACS DICOMweb URL"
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


def check_qido(base_url: str | None, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> QidoCheckResult:
    """Run ``GET {base_url}/studies?limit=1`` and check the answer.

    The request does not go through system proxies and sends no credentials.
    Raises ``UrlError`` for an empty or bad URL and a ``DicomWebError``
    subclass for every other failure, each with a message meant for the user.
    """
    base = normalize_dicomweb_url(base_url)
    if not base:
        raise UrlError("PACS DICOMweb URL is empty. Set it first.")
    url = base + "/studies?limit=1"
    request = urllib.request.Request(url, headers={"Accept": DICOM_JSON}, method="GET")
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
        return QidoCheckResult(base_url=base, status=status, studies_returned=0)
    if len(body) > _MAX_RESPONSE_BYTES:
        raise DicomWebFormatError(f"The QIDO-RS response from {base} is too large for a one-study search.")
    if content_type not in (DICOM_JSON, "application/json"):
        raise DicomWebFormatError(
            f"The server at {base} answered with {content_type}, not DICOM JSON. "
            f"The URL should be the DICOMweb root, for example {EXAMPLE_DCM4CHEE_ROOT}."
        )
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DicomWebFormatError(f"The server at {base} did not answer the study search with valid JSON.") from None
    return QidoCheckResult(base_url=base, status=status, studies_returned=parse_qido_studies(data))


def format_result(result: QidoCheckResult) -> str:
    """One-line summary for the module panel. Shows no patient data."""
    if result.studies_returned:
        return f"Connected to the PACS: QIDO-RS search answered with at least one study (HTTP {result.status})."
    return f"Connected to the PACS: QIDO-RS search answered, no studies yet (HTTP {result.status})."
