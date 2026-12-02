import copy

import nibabel as nib
import numpy as np
import pytest

from ai_worker.nifti import SeriesSkipped, check_series, series_to_nifti


def ras_voxels(image):
    canonical = nib.as_closest_canonical(image)
    return np.asanyarray(canonical.dataobj), canonical.affine


def test_volume_keeps_voxels_and_world_geometry(source):
    image, datasets = source
    ordered, volume = series_to_nifti(datasets)
    expected_voxels, expected_affine = ras_voxels(image)
    voxels, affine = ras_voxels(volume)
    assert volume.get_data_dtype() == np.int16
    assert np.array_equal(voxels, expected_voxels), "voxel values or order differ"
    assert np.allclose(affine, expected_affine, atol=1e-3), f"affine differs:\n{affine}\n{expected_affine}"
    assert [ds.InstanceNumber for ds in ordered] == sorted(ds.InstanceNumber for ds in ordered)


def test_a_complete_ct_series_passes(source):
    check_series(source[1])


def changed(datasets, index, **tags):
    result = [copy.deepcopy(ds) for ds in datasets]
    for name, value in tags.items():
        setattr(result[index], name, value)
    return result


@pytest.mark.parametrize("edit, reason", [
    (lambda d: changed(d, 0, Modality="MR"), "modality MR"),
    (lambda d: changed(d, 2, ImageType=["ORIGINAL", "PRIMARY", "LOCALIZER"]), "localizer"),
    (lambda d: changed(d, 1, BurnedInAnnotation="YES"), "burned-in"),
    (lambda d: d[:9], "9 slices"),
    (lambda d: changed(d, 4, ImageOrientationPatient=[1, 0, 0, 0, 0, -1]), "orientation"),
    (lambda d: [ds for ds in d if ds.InstanceNumber != 5], "evenly spaced"),
    (lambda d: d + changed(d, 0, SOPInstanceUID="1.2.3")[:1], "evenly spaced"),
])
def test_other_series_are_skipped_with_a_reason(source, edit, reason):
    with pytest.raises(SeriesSkipped, match=reason):
        check_series(edit(source[1]))
