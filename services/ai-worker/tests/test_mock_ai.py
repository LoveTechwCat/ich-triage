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
