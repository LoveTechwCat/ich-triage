"""Mock of the AI segmentation service for staging tests: answers with the CT-ICH ground-truth mask of the received volume.

Contract: the MONAI Label infer call, POST /infer/<model>?output=image with multipart field `file` holding a gzip
NIfTI CT volume; the response is a gzip NIfTI uint8 mask on the same grid, `descrip` "hemorrhage mock-ground-truth".
GET /info/ lists the model with that version, as the inference server does, so the AI worker reports it as up.
The volume is matched by a hash of its voxels in RAS orientation, so only a geometrically correct DICOM to NIfTI
conversion finds its mask (status 422 otherwise).

With --labels subtypes the mask carries the subtype label table of the AI worker (1 IVH, 2 IPH, 3 SAH, 4 EDH, 5 SDH):
CT-ICH masks are binary, so each slice takes the subtype the radiologists recorded for it in
hemorrhage_diagnosis_raw_ct.csv, and a slice with several takes the most urgent one (EDH, SDH, SAH, IPH, IVH).

Usage: mock_ai.py --dataset /data/CT-ICH-PhysioNet [--port 8000] [--labels binary|subtypes]
"""
import argparse
import csv
import email.parser
import gzip
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import nibabel as nib
import numpy as np
from nibabel import orientations

VERSION = "mock-ground-truth"
MODEL = "hemorrhage_approved"


def fingerprint(image) -> str:
    canonical = nib.as_closest_canonical(image)
    return hashlib.sha1(np.ascontiguousarray(np.asanyarray(canonical.dataobj).astype(np.int16))).hexdigest()


# CSV column -> mask value of the "subtypes" label table, most urgent first.
SUBTYPES = (("Epidural", 4), ("Subdural", 5), ("Subarachnoid", 3), ("Intraparenchymal", 2), ("Intraventricular", 1))


def slice_subtypes(dataset: Path) -> dict:
    """(patient number, slice index) -> mask value of the most urgent subtype recorded for that slice."""
    values = {}
    with open(dataset / "hemorrhage_diagnosis_raw_ct.csv", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            value = next((v for column, v in SUBTYPES if row[column] == "1"), 0)
            if value:
                values[(int(row["PatientNumber"]), int(row["SliceNumber"]) - 1)] = value
    return values


def build_index(dataset: Path, labels: str = "binary") -> dict:
    """Voxel hash -> (mask path, per-slice label values or None for a binary mask)."""
    subtypes = slice_subtypes(dataset) if labels == "subtypes" else None
    index = {}
    for scan in sorted((dataset / "ct_scans").glob("*.nii")):
        per_slice = None
        if subtypes is not None:
            patient = int(scan.stem)
            per_slice = {z: v for (p, z), v in subtypes.items() if p == patient}
        index[fingerprint(nib.load(scan))] = (dataset / "masks" / scan.name, per_slice)
    return index


def mask_on_grid(entry, volume):
    mask_path, per_slice = entry
    source = nib.load(mask_path)
    values = (np.asanyarray(source.dataobj) > 0).astype(np.uint8)
    if per_slice is not None:
        # CT-ICH numbers slices along the third axis of the stored volume; an unrecorded slice keeps label 1.
        for z in range(values.shape[2]):
            values[:, :, z] *= per_slice.get(z, 1)
    canonical = nib.as_closest_canonical(nib.Nifti1Image(values, source.affine))
    transform = orientations.ornt_transform(orientations.axcodes2ornt("RAS"), orientations.io_orientation(volume.affine))
    labels = np.asanyarray(canonical.as_reoriented(transform).dataobj).astype(np.uint8)
    mask = nib.Nifti1Image(labels, volume.affine)
    mask.header["descrip"] = f"hemorrhage {VERSION}".encode()
    return mask


def uploaded_file(content_type: str, body: bytes) -> bytes:
    message = email.parser.BytesParser().parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode() + body)
    return next(part.get_payload(decode=True) for part in message.get_payload() if part.get_param("name", header="content-disposition") == "file")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.rstrip("/") != "/info":
            self.send_error(404)
            return
        payload = json.dumps({"name": "mock-ai", "models": {MODEL: {"version": VERSION}}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if not self.path.startswith("/infer/"):
            self.send_error(404)
            return
        body = self.rfile.read(int(self.headers["Content-Length"]))
        volume = nib.Nifti1Image.from_bytes(gzip.decompress(uploaded_file(self.headers["Content-Type"], body)))
        entry = self.server.index.get(fingerprint(volume))
        if entry is None:
            self.send_error(422, "volume not found in the dataset")
            return
        payload = gzip.compress(mask_on_grid(entry, volume).to_bytes())
        self.send_response(200)
        self.send_header("Content-Type", "application/gzip")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.log_message("%s -> mask %s", volume.shape, entry[0].name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--labels", choices=("binary", "subtypes"), default="binary")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    server.index = build_index(args.dataset, args.labels)
    print(f"indexed {len(server.index)} volumes, listening on port {args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
