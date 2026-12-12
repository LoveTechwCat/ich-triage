"""HTTP clients: the gateway Orthanc (REST), the research Orthanc (REST) and the inference server (MONAI Label)."""
import gzip
import io
import json

import nibabel as nib
import pydicom
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry


class Orthanc:
    def __init__(self, url, user, password, timeout=60):
        self.url = url.rstrip("/")
        self.session = requests.Session()
        self.session.auth = (user, password) if user else None
        # Orthanc closes idle keep-alive connections, so a reused one can drop before any answer. Every call made
        # here can be repeated: results and research copies have fixed UIDs.
        retry = Retry(total=3, connect=3, read=3, status=0, allowed_methods=None, backoff_factor=0.2)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.timeout = timeout

    def call(self, method, path, **kwargs):
        response = self.session.request(method, f"{self.url}{path}", timeout=self.timeout, **kwargs)
        response.raise_for_status()
        return response

    def get(self, path, **params):
        return self.call("GET", path, params=params or None).json()

    def find(self, path):
        """GET a resource, or None when Orthanc no longer has it."""
        try:
            return self.get(path)
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code == 404:
                return None
            raise

    def file(self, instance_id):
        return self.call("GET", f"/instances/{instance_id}/file").content

    def dataset(self, instance_id):
        return pydicom.dcmread(io.BytesIO(self.file(instance_id)))

    def store(self, dicom_bytes):
        return self.call("POST", "/instances", data=dicom_bytes, headers={"Content-Type": "application/dicom"}).json()

    def send(self, modality, resource_ids):
        """Synchronous C-STORE to a declared modality; an HTTP error means the remote refused or failed."""
        body = json.dumps({"Resources": list(resource_ids), "Synchronous": True})
        return self.call("POST", f"/modalities/{modality}/store", data=body).json()

    def anonymize(self, instance_id, request):
        return self.call("POST", f"/instances/{instance_id}/anonymize", data=json.dumps(request)).content

    def lookup_series(self, series_uid):
        found = self.call("POST", "/tools/lookup", data=series_uid).json()
        return next((item["ID"] for item in found if item["Type"] == "Series"), None)

    def label(self, series_id, label):
        self.call("PUT", f"/series/{series_id}/labels/{label}")

    def series_labels(self, series_id):
        return self.get(f"/series/{series_id}/labels")

    def unlabel(self, series_id, label):
        self.call("DELETE", f"/series/{series_id}/labels/{label}")

    def metadata(self, series_id, name, value):
        self.call("PUT", f"/series/{series_id}/metadata/{name}", data=value.encode())


def to_bytes(ds):
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return buffer.getvalue()


class Inference:
    """MONAI Label inference server, or the mock AI with the same calls."""

    def __init__(self, segment_url, timeout):
        self.segment_url = segment_url
        self.base = segment_url.split("/infer/", 1)[0]
        self.model = segment_url.rstrip("/").rsplit("/", 1)[-1]
        self.timeout = timeout

    def version(self):
        """Version of the model the server would use now, or None when it cannot infer."""
        response = requests.get(f"{self.base}/info/", timeout=5)
        response.raise_for_status()
        model = (response.json().get("models") or {}).get(self.model)
        return str(model.get("version") or "unknown") if model is not None else None

    def segment(self, volume):
        """The mask for a NIfTI volume and the model version written in the mask's header."""
        files = {"file": ("volume.nii.gz", gzip.compress(volume.to_bytes()), "application/gzip")}
        response = requests.post(self.segment_url, params={"output": "image"}, files=files, timeout=self.timeout)
        response.raise_for_status()
        content = response.content
        mask = nib.Nifti1Image.from_bytes(gzip.decompress(content) if content[:2] == b"\x1f\x8b" else content)
        descrip = mask.header["descrip"].item().decode(errors="replace")
        return mask, descrip.removeprefix("hemorrhage ").strip() or "unknown"
