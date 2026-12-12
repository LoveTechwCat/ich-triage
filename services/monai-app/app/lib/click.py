"""Point-guided tool for annotators: a click on blood the AI missed adds that blood to the case's label.

Served as a Deepgrow-type infer task, so the MONAILabel extension of 3D Slicer shows its foreground and background
point tools. It is not a trained model: from each foreground point it grows the connected region of blood-range
voxels (Hounsfield units) inside a bounded box around the point. The Slicer client replaces the whole segment with
the returned mask, so the mask is the AI draft of the case plus the grown regions, minus any region that contains a
background point; manual edits made in Slicer before a click are replaced.
"""
import tempfile

import nibabel as nib
import numpy as np
from monailabel.interfaces.tasks.infer_v2 import InferTask, InferType
from scipy import ndimage

from lib.hemorrhage import LABELS

BLOOD_HU = (50, 100)
HALF_BOX_MM = (40.0, 40.0, 20.0)
SNAP_VOXELS = 3


class HemorrhageClick(InferTask):
    def __init__(self, draft_label, description="Click on missed blood: grows the blood-range region around the point"):
        super().__init__(type=InferType.DEEPGROW, labels=LABELS, dimension=3, description=description)
        self.draft_label = draft_label

    def is_valid(self):
        return True

    def __call__(self, request):
        image = nib.load(request["image"])
        hu = np.asanyarray(image.dataobj).astype(np.float32)
        mask = self.base_mask(request.get("image_id"), hu.shape)
        half_box = np.ceil(np.array(HALF_BOX_MM) / np.array(image.header.get_zooms()[:3])).astype(int)
        for point in request.get("foreground") or []:
            mask |= grow(hu, voxel(point, hu.shape), half_box)
        for point in request.get("background") or []:
            mask &= ~component_at(mask, voxel(point, hu.shape))

        result = nib.Nifti1Image(mask.astype(np.uint8), image.affine)
        result.header["descrip"] = b"hemorrhage click"
        result_file = tempfile.NamedTemporaryFile(suffix=".nii.gz", delete=False).name
        nib.save(result, result_file)
        return result_file, {"label_names": LABELS}

    def base_mask(self, image_id, shape):
        path = self.draft_label(image_id) if image_id else None
        if not path:
            return np.zeros(shape, dtype=bool)
        return np.asanyarray(nib.load(path).dataobj) > 0


def voxel(point, shape):
    return tuple(int(np.clip(round(c), 0, n - 1)) for c, n in zip(point[:3], shape))


def grow(hu, point, half_box):
    lo = np.maximum(np.array(point) - half_box, 0)
    hi = np.minimum(np.array(point) + half_box + 1, hu.shape)
    box = tuple(slice(a, b) for a, b in zip(lo, hi))
    blood = in_blood_range(hu[box])
    # Brain tissue noise reaches the blood range voxel by voxel; a median over the slice plane removes it.
    seed = nearest_true(in_blood_range(ndimage.median_filter(hu[box], size=(3, 3, 1))), tuple(np.array(point) - lo))
    grown = np.zeros(hu.shape, dtype=bool)
    if seed is None:
        return grown
    components, _ = ndimage.label(blood)
    grown[box] = components == components[seed]
    return grown


def in_blood_range(hu):
    return (hu >= BLOOD_HU[0]) & (hu <= BLOOD_HU[1])


def nearest_true(volume, point):
    lo = np.maximum(np.array(point) - SNAP_VOXELS, 0)
    hi = np.minimum(np.array(point) + SNAP_VOXELS + 1, volume.shape)
    candidates = np.argwhere(volume[tuple(slice(a, b) for a, b in zip(lo, hi))]) + lo
    if not len(candidates):
        return None
    return tuple(candidates[np.argmin(np.linalg.norm(candidates - np.array(point), axis=1))])


def component_at(mask, point):
    if not mask[point]:
        return np.zeros(mask.shape, dtype=bool)
    components, _ = ndimage.label(mask)
    return components == components[point]
