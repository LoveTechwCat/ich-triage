"""The module reads the AI SEG and SR as the AI worker is to write them (contract, section 2.3)."""

import io

import pytest

pytest.importorskip("highdicom")

import pydicom

import ai_fixtures as fx
from ICHTriageLib import contract
from ICHTriageLib.dicomweb import SeriesSummary


def roundtrip(ds):
    """Write and read back, as the module reads the file from Slicer's DICOM database."""
    buffer = io.BytesIO()
    ds.save_as(buffer)
    buffer.seek(0)
    return pydicom.dcmread(buffer)


def test_positive_report_gives_volume_per_subtype():
    ct = fx.ct_series()
    labels = ["Intraparenchymal hemorrhage", "Subdural hemorrhage"]
    seg = fx.ai_seg(ct, labels)
    sr = roundtrip(fx.ai_sr(ct, seg, {"Intraparenchymal hemorrhage": 12.5, "Subdural hemorrhage": 3.0}, True))
    report = contract.parse_ai_report(sr)
    assert report.model_version == "v1"
    assert report.volumes_ml == {"Intraparenchymal hemorrhage": 12.5, "Subdural hemorrhage": 3.0}
    assert report.total == 15.5
    assert report.suspected is True
    assert report.summary() == "AI: hemorrhage suspected, 15.5 mL (IPH 12.5, SDH 3.0), model v1."


def test_negative_report_has_no_seg():
    ct = fx.ct_series()
    report = contract.parse_ai_report(roundtrip(fx.ai_sr(ct, None, {}, False, version="v2")))
    assert (report.suspected, report.total, report.volumes_ml) == (False, 0, {})
    assert report.summary() == "AI: no hemorrhage found, model v2."


def test_binary_model_report():
    ct = fx.ct_series()
    seg = fx.ai_seg(ct, ["Hemorrhage"], version="mock-ground-truth")
    sr = roundtrip(fx.ai_sr(ct, seg, {"Hemorrhage": 4.25}, True, version="mock-ground-truth"))
    assert contract.parse_ai_report(sr).summary() == "AI: hemorrhage suspected, 4.2 mL, model mock-ground-truth."


def test_seg_segments_carry_the_agreed_labels():
    ct = fx.ct_series()
    seg = roundtrip(fx.ai_seg(ct, ["Intraventricular hemorrhage", "Epidural hemorrhage"]))
    assert [s.SegmentLabel for s in seg.SegmentSequence] == ["Intraventricular hemorrhage", "Epidural hemorrhage"]
    assert all(s.SegmentLabel in contract.SEGMENT_CODES for s in seg.SegmentSequence)
    assert (seg.SeriesNumber, seg.Manufacturer) == (contract.AI_SEG_SERIES_NUMBER, contract.AI_MANUFACTURER)


def test_report_from_someone_else_is_refused():
    ct = fx.ct_series()
    sr = fx.ai_sr(ct, None, {}, False)
    sr.Manufacturer = "other"
    with pytest.raises(contract.ContractError, match="not written by the AI worker"):
        contract.parse_ai_report(sr)


def _series(uid, modality, description="", manufacturer=contract.AI_MANUFACTURER, number=None):
    return SeriesSummary(uid, modality, number, description, manufacturer)


def test_find_ai_series_pairs_sr_and_seg_of_one_version():
    series = [
        _series("1", "CT", manufacturer="dataset import"),
        _series("2", "SEG", "AI hemorrhage v1", number=900),
        _series("3", "SR", "AI hemorrhage report v1", number=901),
        _series("4", "SEG", "Radiologist correction", manufacturer=contract.FIX_MANUFACTURER, number=950),
    ]
    found = contract.find_ai_series(series)
    assert (found.sr.series_uid, found.seg.series_uid, found.version) == ("3", "2", "v1")


def test_find_ai_series_negative_study_has_sr_only():
    found = contract.find_ai_series([_series("1", "CT"), _series("3", "SR", "AI hemorrhage report v2")])
    assert found.seg is None and found.version == "v2"


def test_find_ai_series_without_result():
    assert contract.find_ai_series([_series("1", "CT", manufacturer="dataset import")]) == contract.AiSeries(None, None)


def test_find_ai_series_does_not_mix_versions():
    found = contract.find_ai_series([_series("2", "SEG", "AI hemorrhage v1"), _series("3", "SR", "AI hemorrhage report v2")])
    assert found.seg is None


def test_fix_attributes_follow_the_contract():
    ct = fx.ct_series()
    seg = roundtrip(fx.ai_seg(ct, ["Hemorrhage"]))
    ai_uid, ai_series = seg.SOPInstanceUID, seg.SeriesInstanceUID
    contract.apply_fix_attributes(seg, ai_uid, "Test^Reader")
    fix = roundtrip(seg)
    assert (fix.Manufacturer, fix.SeriesNumber, fix.ContentLabel) == ("ich-triage-slicer", 950, "RADIOLOGIST_FIX")
    assert fix.SeriesInstanceUID != ai_series and fix.SeriesInstanceUID.startswith("2.25.")
    assert fix.file_meta.MediaStorageSOPInstanceUID == fix.SOPInstanceUID
    assert fix.ContentDescription == ai_uid and str(fix.ContentCreatorName) == "Test^Reader"
    assert fix.StudyInstanceUID == ct[0].StudyInstanceUID


def test_only_a_seg_can_be_a_fix():
    with pytest.raises(contract.ContractError, match="Only a SEG"):
        contract.apply_fix_attributes(fx.ct_series()[0], "2.25.1", "R")
