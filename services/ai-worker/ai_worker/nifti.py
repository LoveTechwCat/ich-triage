"""Checks of a CT series against plan 2.2, and its conversion to one NIfTI volume."""
import nibabel as nib
import numpy as np

from .contract import MIN_SLICES

# DICOM patient coordinates are LPS, NIfTI world coordinates are RAS.
LPS_TO_RAS = np.diag([-1.0, -1.0, 1.0, 1.0])


class SeriesSkipped(Exception):
    """The series is not one the AI may run on; the message is the reason shown as state SKIPPED."""


def check_series(datasets):
    """Raise SeriesSkipped for any series other than one complete axial-style CT volume."""
    if not datasets:
        raise SeriesSkipped("empty series")
    modality = datasets[0].get("Modality", "")
    if modality != "CT":
        raise SeriesSkipped(f"modality {modality or 'missing'}, not CT")
    if any("LOCALIZER" in [str(v).upper() for v in ds.get("ImageType", [])] for ds in datasets):
        raise SeriesSkipped("localizer series")
    if any(str(ds.get("BurnedInAnnotation", "NO")).upper() == "YES" for ds in datasets):
        raise SeriesSkipped("burned-in annotation")
    if len(datasets) < MIN_SLICES:
        raise SeriesSkipped(f"{len(datasets)} slices, at least {MIN_SLICES} needed")
    if any("ImageOrientationPatient" not in ds or "ImagePositionPatient" not in ds for ds in datasets):
        raise SeriesSkipped("slices without position or orientation")
    sort_slices(datasets)


def sort_slices(datasets):
    """Return the slices sorted along the slice normal and the step between two slices (LPS, mm)."""
    orientation = np.array(datasets[0].ImageOrientationPatient, dtype=float)
    if any(not np.allclose(ds.ImageOrientationPatient, orientation, atol=1e-4) for ds in datasets):
        raise SeriesSkipped("more than one orientation")
    normal = np.cross(orientation[:3], orientation[3:])
    ordered = sorted(datasets, key=lambda ds: float(np.dot(normal, ds.ImagePositionPatient)))
    positions = np.array([ds.ImagePositionPatient for ds in ordered], dtype=float)
    steps = np.diff(positions, axis=0)
    if len(ordered) < 2 or np.linalg.norm(steps[0]) < 1e-3 or not np.allclose(steps, steps[0], atol=1e-2):
        raise SeriesSkipped("slices are not evenly spaced")
    return ordered, orientation, steps[0]


def series_to_nifti(datasets):
    """Return the sorted slices and the volume as an int16 HU NIfTI image.

    Voxel (i, j, k) is column i, row j of the k-th sorted slice.
    """
    ordered, orientation, step = sort_slices(datasets)
    row_spacing, column_spacing = (float(v) for v in ordered[0].PixelSpacing)
    affine = np.eye(4)
    affine[:3, 0] = orientation[:3] * column_spacing
    affine[:3, 1] = orientation[3:] * row_spacing
    affine[:3, 2] = step
    affine[:3, 3] = np.array(ordered[0].ImagePositionPatient, dtype=float)

    hu = [ds.pixel_array * float(ds.get("RescaleSlope", 1)) + float(ds.get("RescaleIntercept", 0)) for ds in ordered]
    volume = np.round(np.stack([slice_hu.T for slice_hu in hu], axis=-1)).astype(np.int16)
    image = nib.Nifti1Image(volume, LPS_TO_RAS @ affine)
    image.header.set_xyzt_units("mm")
    return ordered, image
