"""AI SEG and SR built to plan 2.3 from a mask on the grid of the converted CT volume."""
from dataclasses import dataclass

import highdicom as hd
import numpy as np
from pydicom.sr.codedict import codes
from pydicom.uid import generate_uid

from .contract import (
    ALGORITHM_NAME, ICH_SUSPECTED, MANUFACTURER, MILLILITER, SEG_DESCRIPTION, SEG_SERIES_NUMBER, SR_DESCRIPTION,
    SR_SERIES_NUMBER, TOTAL_GROUP, Label,
)

CT_HEAD = codes.LN.CTHead if hasattr(codes.LN, "CTHead") else hd.sr.CodedConcept("24725-4", "LN", "CT Head")


class ContractError(ValueError):
    """The AI answer breaks the contract (wrong grid, unknown label); retrying does not help."""


@dataclass
class Analysis:
    labels: np.ndarray            # mask values on the volume grid (i, j, k)
    present: tuple[Label, ...]    # labels with at least one voxel, in label table order
    volumes_ml: dict[str, float]  # Segment Label -> mL
    total_ml: float

    def positive(self, min_ml):
        return self.total_ml >= min_ml


def analyse(image, mask, table):
    """Check that the mask lies on the volume grid and uses only values of the label table, and measure it."""
    if mask.shape[:3] != image.shape or not np.allclose(mask.affine, image.affine, atol=1e-3):
        raise ContractError(f"mask grid {mask.shape} does not match the volume grid {image.shape}")
    labels = np.rint(np.asanyarray(mask.dataobj)).reshape(image.shape).astype(np.int16)
    known = {label.value for label in table}
    unknown = sorted(set(np.unique(labels).tolist()) - known - {0})
    if unknown:
        raise ContractError(f"mask values {unknown} are not in the label table")
    voxel_ml = float(np.prod(image.header.get_zooms()[:3])) / 1000
    counts = {label: int((labels == label.value).sum()) for label in table}
    present = tuple(label for label in table if counts[label])
    volumes = {label.segment_label: round(counts[label] * voxel_ml, 2) for label in present}
    return Analysis(labels, present, volumes, round(sum(counts.values()) * voxel_ml, 2))


def uid(*parts):
    return generate_uid(entropy_srcs=[str(p) for p in parts])


def ai_segment(number, label, version, algorithm_name=ALGORITHM_NAME):
    return hd.seg.SegmentDescription(
        segment_number=number,
        segment_label=label,
        segmented_property_category=codes.SCT.MorphologicallyAbnormalStructure,
        segmented_property_type=codes.SCT.Hemorrhage,
        algorithm_type=hd.seg.SegmentAlgorithmTypeValues.AUTOMATIC,
        algorithm_identification=hd.AlgorithmIdentificationSequence(
            name=algorithm_name, version=version, family=codes.cid7162.ArtificialIntelligence),
    )


def frames_of(analysis):
    """Frames (slice, row, column, segment) in the order of the sorted slices, one plane per present label."""
    by_slice = analysis.labels.transpose(2, 1, 0)
    return np.stack([by_slice == label.value for label in analysis.present], axis=-1).astype(np.uint8)


def build_ai_seg(ordered, analysis, version, algorithm_name=ALGORITHM_NAME):
    """The AI SEG, or None for an empty mask: a SEG cannot have zero segments."""
    if not analysis.present:
        return None
    key = (ordered[0].SeriesInstanceUID, algorithm_name, version)
    return hd.seg.Segmentation(
        source_images=ordered,
        pixel_array=frames_of(analysis),
        segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=[ai_segment(n, label.segment_label, version, algorithm_name)
                              for n, label in enumerate(analysis.present, start=1)],
        series_instance_uid=uid(*key, "series"),
        series_number=SEG_SERIES_NUMBER,
        sop_instance_uid=uid(*key, "instance"),
        instance_number=1,
        manufacturer=MANUFACTURER,
        manufacturer_model_name=algorithm_name,
        software_versions=version,
        device_serial_number="gateway",
        series_description=SEG_DESCRIPTION.format(version=version),
    )


def build_ai_sr(ordered, seg, analysis, version, positive_min_ml):
    """TID 1500 report: one volume per SEG segment (Tracking Identifier = Segment Label), then the total volume and
    "ICH suspected" in the group "All hemorrhage"."""
    series_uid = ordered[0].SeriesInstanceUID
    key = (series_uid, ALGORITHM_NAME, version)
    groups = []
    if seg is not None:
        for item in seg.SegmentSequence:
            groups.append(hd.sr.VolumetricROIMeasurementsAndQualitativeEvaluations(
                tracking_identifier=hd.sr.TrackingIdentifier(
                    uid=uid(*key, "tracking", item.SegmentLabel), identifier=item.SegmentLabel),
                referenced_segment=hd.sr.ReferencedSegment(
                    sop_class_uid=seg.SOPClassUID,
                    sop_instance_uid=seg.SOPInstanceUID,
                    segment_number=item.SegmentNumber,
                    source_series=hd.sr.SourceSeriesForSegmentation(series_uid),
                ),
                measurements=[hd.sr.Measurement(
                    name=codes.SCT.Volume, value=analysis.volumes_ml[item.SegmentLabel], unit=MILLILITER)],
            ))
    groups.append(hd.sr.MeasurementsAndQualitativeEvaluations(
        tracking_identifier=hd.sr.TrackingIdentifier(uid=uid(*key, "tracking", TOTAL_GROUP), identifier=TOTAL_GROUP),
        measurements=[hd.sr.Measurement(name=codes.SCT.Volume, value=analysis.total_ml, unit=MILLILITER)],
        qualitative_evaluations=[hd.sr.QualitativeEvaluation(
            name=ICH_SUSPECTED, value=codes.SCT.Yes if analysis.positive(positive_min_ml) else codes.SCT.No)],
    ))
    report = hd.sr.MeasurementReport(
        observation_context=hd.sr.ObservationContext(
            observer_device_context=hd.sr.ObserverContext(
                observer_type=codes.DCM.Device,
                observer_identifying_attributes=hd.sr.DeviceObserverIdentifyingAttributes(
                    uid=uid(ALGORITHM_NAME, version, "device"), name=ALGORITHM_NAME, model_name=version),
            )),
        procedure_reported=CT_HEAD,
        imaging_measurements=groups,
    )
    sr = hd.sr.ComprehensiveSR(
        evidence=list(ordered) + ([seg] if seg is not None else []),
        content=report,
        series_instance_uid=uid(*key, "sr-series"),
        series_number=SR_SERIES_NUMBER,
        sop_instance_uid=uid(*key, "sr-instance"),
        instance_number=1,
        manufacturer=MANUFACTURER,
    )
    sr.ManufacturerModelName = ALGORITHM_NAME
    sr.SoftwareVersions = version
    sr.SeriesDescription = SR_DESCRIPTION.format(version=version)
    return sr
