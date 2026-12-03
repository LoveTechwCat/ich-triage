import os
import random
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import psycopg
import pytest

REPO = Path(__file__).resolve().parents[3]
# The CT-ICH loader (Clinical side) writes the test CT, so the checks follow its pixel layout; the mock AI is the
# stand-in for the inference server.
sys.path[:0] = [str(REPO / "deploy" / "staging" / "tools"), str(REPO / "tools")]

from load_nifti import slices  # noqa: E402

# Same orientation and spacing as the CT-ICH scans (LAS, 0.45 mm pixels, 5 mm slices), reduced grid.
SOURCE_AFFINE = np.array([[-0.45, 0, 0, 115.0], [0, 0.45, 0, -96.0], [0, 0, 5.0, -40.0], [0, 0, 0, 1]])
SHAPE = (16, 12, 12)


@pytest.fixture
def source(tmp_path):
    """The source NIfTI volume and its DICOM slices, shuffled as they may arrive."""
    volume = np.random.default_rng(7).integers(-1024, 2000, SHAPE).astype(np.int16)
    path = tmp_path / "001.nii"
    nib.save(nib.Nifti1Image(volume, SOURCE_AFFINE), path)
    datasets = list(slices(path, "TEST"))
    random.Random(3).shuffle(datasets)
    return nib.load(path), datasets


def mask_on_grid(mask, image):
    """Reorient a mask drawn on the source grid onto the grid of `image`, as the AI service returns it."""
    source = nib.as_closest_canonical(nib.Nifti1Image(mask, SOURCE_AFFINE))
    transform = nib.orientations.ornt_transform(
        nib.orientations.axcodes2ornt("RAS"), nib.orientations.io_orientation(image.affine))
    return nib.Nifti1Image(np.asanyarray(source.as_reoriented(transform).dataobj), image.affine)


@pytest.fixture
def database_url():
    """An empty database for one test. Needs TEST_DATABASE_URL (a database the test may wipe)."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    return url


@pytest.fixture
def store(database_url):
    from ai_worker import jobs
    with jobs.connect(database_url) as conn:
        jobs.migrate(conn)
        yield jobs.Jobs(conn)


def settings(**overrides):
    from ai_worker.config import load
    env = {"DATABASE_URL": "postgresql://unused", "AI_SEGMENT_URL": "http://ai:8000/infer/hemorrhage_approved",
           "ICH_POSITIVE_MIN_ML": "0.01", **{k.upper(): str(v) for k, v in overrides.items()}}
    return load(env)
