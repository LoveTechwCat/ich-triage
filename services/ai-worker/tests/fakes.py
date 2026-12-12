"""In-memory stand-ins for the gateway Orthanc, the research Orthanc and the inference server."""
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pydicom
import requests

from ai_worker.clients import to_bytes
from conftest import mask_on_grid

# The research Orthanc refuses user metadata it does not declare, so the fake reads the same declaration.
RESEARCH_COMPOSE = Path(__file__).resolve().parents[3] / "deploy" / "staging" / "research" / "docker-compose.yml"
DECLARED_METADATA = set(json.loads(re.search(r"ORTHANC__USER_METADATA: '(.+)'", RESEARCH_COMPOSE.read_text()).group(1)))


class FakeOrthanc:
    def __init__(self):
        self.instances, self.series, self.studies = {}, {}, {}
        self.changes, self.sent, self.labels, self.meta = [], [], {}, {}
        self.send_failures = 0

    def add(self, ds, change=True):
        iid, sid, stid = "i" + ds.SOPInstanceUID, "s" + ds.SeriesInstanceUID, "t" + ds.StudyInstanceUID
        self.instances[iid] = to_bytes(ds)
        now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        self.studies.setdefault(stid, {"MainDicomTags": {
            "StudyInstanceUID": ds.StudyInstanceUID, "AccessionNumber": ds.get("AccessionNumber", ""),
            "StudyDate": ds.get("StudyDate", ""), "StudyTime": ds.get("StudyTime", "")}})
        if sid not in self.series:
            self.series[sid] = {"ID": sid, "Instances": [], "ParentStudy": stid, "MainDicomTags": {
                "SeriesInstanceUID": ds.SeriesInstanceUID, "Modality": ds.Modality,
                "Manufacturer": ds.get("Manufacturer", "")}}
            if change:
                self.change("NewSeries", sid)
        if iid not in self.series[sid]["Instances"]:
            self.series[sid]["Instances"].append(iid)
        self.series[sid]["LastUpdate"] = now
        return {"ID": iid, "ParentSeries": sid}

    def change(self, kind, sid):
        self.changes.append({"ChangeType": kind, "ID": sid, "ResourceType": "Series", "Seq": len(self.changes) + 1,
                             "Date": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")})

    def find(self, path):
        kind, rid = path.strip("/").split("/")[:2]
        return {"series": self.series, "studies": self.studies}[kind].get(rid)

    def get(self, path, **params):
        if path == "/changes":
            if "last" in params:
                return {"Changes": self.changes[-1:], "Done": True, "Last": len(self.changes)}
            page = [c for c in self.changes if c["Seq"] > params["since"]][:params["limit"]]
            return {"Changes": page, "Done": len(page) < params["limit"],
                    "Last": page[-1]["Seq"] if page else params["since"]}
        if path.endswith("/simplified-tags"):
            ds = self.dataset(path.split("/")[2])
            return {"Manufacturer": ds.get("Manufacturer", "")}
        return self.find(path)

    def dataset(self, iid):
        return pydicom.dcmread(io.BytesIO(self.instances[iid]))

    def datasets(self, sid):
        return [self.dataset(i) for i in self.series[sid]["Instances"]]

    def store(self, data):
        return self.add(pydicom.dcmread(io.BytesIO(data)), change=False)

    def send(self, modality, ids):
        if self.send_failures:
            self.send_failures -= 1
            raise requests.ConnectionError("association refused")
        self.sent += [(modality, self.dataset(i)) for i in ids]

    def anonymize(self, iid, request):
        ds = self.dataset(iid)
        for name, value in request["Replace"].items():
            setattr(ds, name, value)
        ds.AccessionNumber = ""
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        return to_bytes(ds)

    def lookup_series(self, uid):
        return "s" + uid if "s" + uid in self.series else None

    def label(self, sid, label):
        self.labels.setdefault(sid, set()).add(label)

    def series_labels(self, sid):
        return sorted(self.labels.get(sid, set()))

    def unlabel(self, sid, label):
        self.labels.get(sid, set()).discard(label)

    def metadata(self, sid, name, value):
        if name not in DECLARED_METADATA:
            raise requests.HTTPError(f"404 Client Error: metadata {name} is not declared in UserMetadata")
        self.meta.setdefault(sid, {})[name] = value


class FakeInference:
    def __init__(self, mask=None, version="v1", up=True):
        self.mask, self.version_name, self.up, self.calls, self.error = mask, version, up, 0, None

    def version(self):
        return self.version_name if self.up else None

    def segment(self, volume):
        self.calls += 1
        if self.error:
            raise self.error
        mask = mask_on_grid(self.mask, volume)
        mask.header["descrip"] = f"hemorrhage {self.version_name}".encode()
        return mask, self.version_name
