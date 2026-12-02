"""Seeds the research Orthanc with CT-ICH cases and their ground-truth masks as reviewed SEG labels.

The public dataset is already de-identified, so it enters the label store directly; later labels come from the
gateway (AI drafts) and from MONAI Label (annotator saves). Runs in the MONAI Label image:

docker run --rm --network host -e RESEARCH_USER=gateway -e RESEARCH_PASSWORD \
  -v "$PWD/tools:/tools:ro" -v "$PWD/../../tools:/mock:ro" -v "$PWD/../../services/ai-worker:/ai-worker:ro" \
  -v /path/to/CT-ICH-PhysioNet:/data:ro --entrypoint python medical-ai/monai-label:0.8.8 /tools/seed_research.py \
  --orthanc http://<host>:8043 --dataset /data --exclude 054 070 078
"""
import argparse
import io
import os
import sys
from pathlib import Path

import highdicom as hd
import numpy as np
import requests
from pydicom.uid import generate_uid

sys.path += ["/tools", "/mock", "/ai-worker"]
from ai_worker.nifti import series_to_nifti  # noqa: E402
from ai_worker.results import ai_segment  # noqa: E402
from load_nifti import slices  # noqa: E402
from mock_ai import mask_on_grid  # noqa: E402

SOURCE = "CT-ICH ground truth"


def label_seg(ordered, mask):
    """The ground truth as a one-segment SEG, also when it is empty: a negative case is a label too."""
    frames = (np.asanyarray(mask.dataobj) > 0).transpose(2, 1, 0).astype(np.uint8)
    key = [ordered[0].SeriesInstanceUID, SOURCE]
    return hd.seg.Segmentation(
        source_images=ordered, pixel_array=frames, segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=[ai_segment(1, "Hemorrhage", "1.0", SOURCE)],
        series_instance_uid=generate_uid(entropy_srcs=key + ["series"]), series_number=900,
        sop_instance_uid=generate_uid(entropy_srcs=key + ["instance"]), instance_number=1,
        manufacturer="PhysioNet", manufacturer_model_name=SOURCE, software_versions="1.0",
        device_serial_number="dataset", series_description=SOURCE)


def upload(session, url, dataset):
    buffer = io.BytesIO()
    dataset.save_as(buffer, enforce_file_format=True)
    response = session.post(f"{url}/instances", data=buffer.getvalue())
    response.raise_for_status()
    return response.json()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--orthanc", required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--exclude", nargs="*", default=[], help="case numbers kept for the clinical path")
    args = parser.parse_args()

    session = requests.Session()
    session.auth = (os.environ["RESEARCH_USER"], os.environ["RESEARCH_PASSWORD"])
    for ct in sorted((args.dataset / "ct_scans").glob("*.nii")):
        if ct.stem in args.exclude:
            continue
        datasets = list(slices(ct, "CTICH"))
        ordered, volume = series_to_nifti(datasets)
        seg = label_seg(ordered, mask_on_grid(args.dataset / "masks" / ct.name, volume))
        for dataset in datasets:
            upload(session, args.orthanc, dataset)
        series = upload(session, args.orthanc, seg)["ParentSeries"]
        for path, body in (("labels/reviewed", ""), ("metadata/Author", "PhysioNet CT-ICH"), ("metadata/Role", "dataset")):
            session.put(f"{args.orthanc}/series/{series}/{path}", data=body).raise_for_status()
        print(f"{ct.stem}: {len(datasets)} slices + reviewed SEG", flush=True)


if __name__ == "__main__":
    main()
