"""The mock AI (tools/mock_ai.py) answers the worker's calls like the inference server, with the ground truth."""
import threading
from http.server import ThreadingHTTPServer

import nibabel as nib
import numpy as np
import pytest

import mock_ai
from ai_worker.clients import Inference
from ai_worker.contract import LABEL_TABLES
from ai_worker.nifti import series_to_nifti
from ai_worker.results import analyse
from conftest import SHAPE, SOURCE_AFFINE


@pytest.fixture
def server(tmp_path, source):
    image, _ = source
    (tmp_path / "ct_scans").mkdir()
    (tmp_path / "masks").mkdir()
    nib.save(image, tmp_path / "ct_scans" / "001.nii")
    mask = np.zeros(SHAPE, np.uint8)
    mask[3:9, 2:6, 4:7] = 1
    nib.save(nib.Nifti1Image(mask, SOURCE_AFFINE), tmp_path / "masks" / "001.nii")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), mock_ai.Handler)
    httpd.index = mock_ai.build_index(tmp_path)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", mask
    httpd.shutdown()


def test_the_ground_truth_comes_back_on_the_converted_grid(server, source):
    url, mask = server
    inference = Inference(f"{url}/infer/hemorrhage_approved", timeout=30)
    assert inference.version() == "mock-ground-truth"
    ordered, volume = series_to_nifti(source[1])
    answer, version = inference.segment(volume)
    assert version == "mock-ground-truth"
    analysis = analyse(volume, answer, LABEL_TABLES["binary"])
    assert int((analysis.labels > 0).sum()) == int(mask.sum())
    # Back in the source orientation the voxels are exactly the ground truth.
    back = nib.as_closest_canonical(nib.Nifti1Image(analysis.labels.astype(np.uint8), volume.affine))
    truth = nib.as_closest_canonical(nib.Nifti1Image(mask, SOURCE_AFFINE))
    assert np.array_equal(np.asanyarray(back.dataobj), np.asanyarray(truth.dataobj))


def test_with_subtypes_each_slice_takes_the_subtype_the_radiologists_recorded(tmp_path, source):
    image, datasets = source
    (tmp_path / "ct_scans").mkdir()
    (tmp_path / "masks").mkdir()
    nib.save(image, tmp_path / "ct_scans" / "001.nii")
    mask = np.zeros(SHAPE, np.uint8)
    mask[3:9, 2:6, 4:7] = 1
    nib.save(nib.Nifti1Image(mask, SOURCE_AFFINE), tmp_path / "masks" / "001.nii")
    rows = ["PatientNumber,SliceNumber,Intraventricular,Intraparenchymal,Subarachnoid,Epidural,Subdural,No_Hemorrhage,"
            "Fracture_Yes_No"]
    subtypes = {5: "0,0,0,1,0", 6: "0,1,0,0,1", 7: "1,0,0,0,0"}  # z 4: EDH, z 5: IPH and SDH, z 6: IVH
    rows += [f"1,{n},{subtypes.get(n, '0,0,0,0,0')},{0 if n in subtypes else 1},0" for n in range(1, SHAPE[2] + 1)]
    (tmp_path / "hemorrhage_diagnosis_raw_ct.csv").write_text("\n".join(rows) + "\n")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), mock_ai.Handler)
    httpd.index = mock_ai.build_index(tmp_path, labels="subtypes")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        _, volume = series_to_nifti(datasets)
        answer, _ = Inference(f"http://127.0.0.1:{httpd.server_port}/infer/hemorrhage_approved", 30).segment(volume)
    finally:
        httpd.shutdown()
    analysis = analyse(volume, answer, LABEL_TABLES["subtypes"])
    counts = dict(zip(*np.unique(analysis.labels[analysis.labels > 0], return_counts=True)))
    assert counts == {1: 24, 4: 24, 5: 24}, "a slice with two subtypes takes the more urgent one, SDH over IPH"
    assert set(analysis.volumes_ml) == {"Intraventricular hemorrhage", "Epidural hemorrhage", "Subdural hemorrhage"}
