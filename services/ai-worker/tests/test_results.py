import nibabel as nib
import numpy as np
import pytest
from pydicom.sr.codedict import codes

from ai_worker.contract import LABEL_TABLES, SEG_SERIES_NUMBER, SR_SERIES_NUMBER, TOTAL_GROUP
from ai_worker.nifti import series_to_nifti
from ai_worker.results import ContractError, analyse, build_ai_seg, build_ai_sr
from conftest import SHAPE, mask_on_grid

BINARY, SUBTYPES = LABEL_TABLES["binary"], LABEL_TABLES["subtypes"]
VOXEL_ML = 0.45 * 0.45 * 5.0 / 1000


def frame_sources(seg):
    return [frame.DerivationImageSequence[0].SourceImageSequence[0].ReferencedSOPInstanceUID
            for frame in seg.PerFrameFunctionalGroupsSequence]


def read_report(sr):
    """Volumes per Tracking Identifier and the "ICH suspected" value, read back from the SR content tree."""
    volumes, suspected = {}, None
    for group in sr.ContentSequence:
        if group.ConceptNameCodeSequence[0].CodeMeaning != "Imaging Measurements":
            continue
        for item in group.ContentSequence:
            label = next(c.TextValue for c in item.ContentSequence
                         if c.ConceptNameCodeSequence[0].CodeMeaning == "Tracking Identifier")
            for c in item.ContentSequence:
                if c.ValueType == "NUM" and c.ConceptNameCodeSequence[0].CodeValue == "118565006":
                    value = c.MeasuredValueSequence[0]
                    assert value.MeasurementUnitsCodeSequence[0].CodeValue == "ml"
                    volumes[label] = float(value.NumericValue)
                if c.ValueType == "CODE" and c.ConceptNameCodeSequence[0].CodeMeaning == "ICH suspected":
                    suspected = c.ConceptCodeSequence[0].CodeMeaning
    return volumes, suspected


def result(source, mask, table=BINARY, version="v1", min_ml=0.01):
    ordered, volume = series_to_nifti(source[1])
    analysis = analyse(volume, mask_on_grid(mask, volume), table)
    seg = build_ai_seg(ordered, analysis, version)
    return ordered, analysis, seg, build_ai_sr(ordered, seg, analysis, version, positive_min_ml=min_ml)


def test_seg_frames_reference_the_masked_slices(source):
    mask = np.zeros(SHAPE, np.uint8)
    mask[3:7, 2:5, 1] = 1
    mask[10, 8, 3] = 1
    _, _, seg, _ = result(source, mask)

    by_uid = {ds.SOPInstanceUID: ds for ds in source[1]}
    referenced = [by_uid[uid] for uid in frame_sources(seg)]
    assert sorted(ds.InstanceNumber for ds in referenced) == [2, 4]
    for frame, ds in zip(seg.pixel_array, referenced):
        k = ds.InstanceNumber - 1
        # Same pixel layout as the CT slice written by the loader.
        assert np.array_equal(frame, mask[:, ::-1, k].T), f"mask pixels misplaced on slice {k}"


def test_seg_attributes_follow_the_contract(source):
    mask = np.zeros(SHAPE, np.uint8)
    mask[2:4, 2:4, 5] = 1
    ordered, _, seg, _ = result(source, mask, version="v7")
    assert (seg.Modality, seg.SOPClassUID) == ("SEG", "1.2.840.10008.5.1.4.1.1.66.4")
    assert seg.StudyInstanceUID == ordered[0].StudyInstanceUID
    assert seg.FrameOfReferenceUID == ordered[0].FrameOfReferenceUID
    assert (seg.SeriesNumber, seg.SeriesDescription) == (SEG_SERIES_NUMBER, "AI hemorrhage v7")
    assert (seg.Manufacturer, seg.ManufacturerModelName, seg.SoftwareVersions) == (
        "medical-ai", "ich-segmentation", "v7")
    assert seg.SegmentationType == "BINARY"
    [segment] = seg.SegmentSequence
    assert (segment.SegmentLabel, segment.SegmentAlgorithmType) == ("Hemorrhage", "AUTOMATIC")
    referenced = {item.ReferencedSOPInstanceUID for item in seg.ReferencedSeriesSequence[0].ReferencedInstanceSequence}
    assert referenced == {ds.SOPInstanceUID for ds in ordered}


def test_uids_are_stable_across_runs_and_change_with_the_version(source):
    mask = np.ones(SHAPE, np.uint8)
    _, _, seg1, sr1 = result(source, mask)
    _, _, seg2, sr2 = result(source, mask)
    _, _, seg3, sr3 = result(source, mask, version="v2")
    assert (seg1.SeriesInstanceUID, seg1.SOPInstanceUID) == (seg2.SeriesInstanceUID, seg2.SOPInstanceUID)
    assert (sr1.SeriesInstanceUID, sr1.SOPInstanceUID) == (sr2.SeriesInstanceUID, sr2.SOPInstanceUID)
    assert seg3.SOPInstanceUID != seg1.SOPInstanceUID and sr3.SOPInstanceUID != sr1.SOPInstanceUID
    assert len({seg1.SeriesInstanceUID, sr1.SeriesInstanceUID, seg1.SOPInstanceUID, sr1.SOPInstanceUID}) == 4


def test_sr_reports_the_segment_volumes_total_and_finding(source):
    mask = np.zeros(SHAPE, np.uint8)
    mask[2:6, 2:6, 4:6] = 1
    ordered, analysis, seg, sr = result(source, mask)
    expected = round(32 * VOXEL_ML, 2)
    assert analysis.volumes_ml == {"Hemorrhage": expected}
    assert sr.SOPClassUID == "1.2.840.10008.5.1.4.1.1.88.33"
    assert (sr.SeriesNumber, sr.SeriesDescription) == (SR_SERIES_NUMBER, "AI hemorrhage report v1")
    assert (sr.Manufacturer, sr.ManufacturerModelName, sr.SoftwareVersions) == ("medical-ai", "ich-segmentation", "v1")
    assert sr.StudyInstanceUID == ordered[0].StudyInstanceUID
    volumes, suspected = read_report(sr)
    assert volumes == pytest.approx({"Hemorrhage": expected, TOTAL_GROUP: expected})
    assert suspected == "Yes"
    evidence = {s.SeriesInstanceUID for s in sr.CurrentRequestedProcedureEvidenceSequence[0].ReferencedSeriesSequence}
    assert evidence == {ordered[0].SeriesInstanceUID, seg.SeriesInstanceUID}


def test_empty_mask_gives_an_sr_and_no_seg(source):
    _, analysis, seg, sr = result(source, np.zeros(SHAPE, np.uint8))
    assert seg is None and not analysis.present
    volumes, suspected = read_report(sr)
    assert volumes == {TOTAL_GROUP: 0.0} and suspected == "No"


def test_a_few_voxels_below_the_threshold_are_negative(source):
    mask = np.zeros(SHAPE, np.uint8)
    mask[2:6, 2:6, 4:6] = 1
    _, analysis, seg, sr = result(source, mask, min_ml=0.1)
    assert seg is not None and analysis.total_ml == 0.03 and not analysis.positive(0.1)
    assert read_report(sr)[1] == "No"


def test_subtypes_become_segments_in_label_table_order(source):
    mask = np.zeros(SHAPE, np.uint8)
    mask[1:3, 1:3, 2] = 5
    mask[8:10, 8:10, 7] = 2
    _, analysis, seg, sr = result(source, mask, table=SUBTYPES)
    assert [(s.SegmentNumber, s.SegmentLabel) for s in seg.SegmentSequence] == [
        (1, "Intraparenchymal hemorrhage"), (2, "Subdural hemorrhage")]
    volumes, _ = read_report(sr)
    assert set(volumes) == {"Intraparenchymal hemorrhage", "Subdural hemorrhage", TOTAL_GROUP}
    assert volumes[TOTAL_GROUP] == pytest.approx(round(8 * VOXEL_ML, 2))


def test_a_value_outside_the_label_table_breaks_the_contract(source):
    mask = np.zeros(SHAPE, np.uint8)
    mask[1, 1, 1] = 3
    with pytest.raises(ContractError, match=r"\[3\]"):
        result(source, mask)


def test_mask_on_another_grid_is_rejected(source):
    _, volume = series_to_nifti(source[1])
    shifted = volume.affine.copy()
    shifted[0, 3] += 5
    for mask in (nib.Nifti1Image(np.zeros(SHAPE, np.uint8), shifted),
                 nib.Nifti1Image(np.zeros((16, 12, 4), np.uint8), volume.affine)):
        with pytest.raises(ContractError):
            analyse(volume, mask, BINARY)
