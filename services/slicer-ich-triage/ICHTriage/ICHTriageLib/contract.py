"""What the PACS holds for one study, as agreed between the Clinical and AI inference sides.

The agreement is the "Clinical + AI Inference implementation plan", section 2, and the design pages
(Slicer + MONAI, section 3 and 5). In short:

- AI SEG: series 900, Manufacturer medical-ai, description "AI hemorrhage <version>", one segment per subtype
  present. Sent only when the mask is not empty.
- AI SR: series 901, Manufacturer medical-ai, description "AI hemorrhage report <version>", TID 1500. One
  measurement group per segment whose Tracking Identifier is the Segment Label, plus one group "All hemorrhage"
  with the total volume and the "ICH suspected" evaluation. Always sent.
- Radiologist fix: a new SEG, series 950, Manufacturer ich-triage-slicer.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from .dicomweb import SeriesSummary

AI_MANUFACTURER = "medical-ai"
FIX_MANUFACTURER = "ich-triage-slicer"
AI_SEG_SERIES_NUMBER = 900
AI_SR_SERIES_NUMBER = 901
FIX_SERIES_NUMBER = 950
AI_SEG_PREFIX = "AI hemorrhage "
AI_SR_PREFIX = "AI hemorrhage report "
TOTAL_GROUP = "All hemorrhage"
SUSPECTED = "ICH suspected"

# Segment Label -> short code used by the Triage API. Order of the AI team's label table (placeholder until
# they deliver it); the binary model only uses "Hemorrhage".
SEGMENT_CODES = {
    "Hemorrhage": "HEMORRHAGE",
    "Intraventricular hemorrhage": "IVH",
    "Intraparenchymal hemorrhage": "IPH",
    "Subarachnoid hemorrhage": "SAH",
    "Epidural hemorrhage": "EDH",
    "Subdural hemorrhage": "SDH",
}

VOLUME_CODE = ("118565006", "SCT")
_TO_ML = {"ml": 1.0, "mL": 1.0, "cm3": 1.0, "mm3": 0.001}


class ContractError(Exception):
    """The study does not hold what the module needs. The message is shown to the user."""


def pick_ct_series(series: list[SeriesSummary]) -> SeriesSummary:
    """The CT series to read: the one with the most images, so a scout or a dose page is never picked."""
    cts = [s for s in series if s.modality == "CT"]
    if not cts:
        raise ContractError("The study has no CT series.")
    return max(cts, key=lambda s: s.instances or 0)


def model_version(description: str) -> str:
    for prefix in (AI_SR_PREFIX, AI_SEG_PREFIX):
        if description.startswith(prefix):
            return description[len(prefix):].strip()
    return ""


@dataclass(frozen=True)
class AiSeries:
    sr: SeriesSummary | None
    seg: SeriesSummary | None

    @property
    def version(self) -> str:
        return model_version(self.sr.description) if self.sr else ""


def find_ai_series(series: list[SeriesSummary]) -> AiSeries:
    """The AI SR of the study and the SEG of the same model version.

    A rerun with the same model replaces both (same UIDs). After a model change a study can hold results of two
    versions; QIDO-RS gives no order we can trust, so we take the SR listed last.
    """
    ai = [s for s in series if s.manufacturer == AI_MANUFACTURER]
    reports = [s for s in ai if s.modality == "SR"]
    if not reports:
        return AiSeries(None, None)
    sr = reports[-1]
    version = model_version(sr.description)
    segs = [s for s in ai if s.modality == "SEG" and model_version(s.description) == version]
    return AiSeries(sr, segs[-1] if segs else None)


@dataclass
class AiReport:
    model_version: str = ""
    volumes_ml: dict[str, float] = field(default_factory=dict)
    total_ml: float | None = None
    suspected: bool | None = None

    @property
    def total(self) -> float:
        return self.total_ml if self.total_ml is not None else sum(self.volumes_ml.values())

    def summary(self) -> str:
        if self.suspected is None:
            finding = "AI result without a finding"
        else:
            finding = "AI: hemorrhage suspected" if self.suspected else "AI: no hemorrhage found"
        parts = [finding]
        if self.volumes_ml or self.total_ml:
            details = ", ".join(f"{SEGMENT_CODES.get(label, label)} {ml:.1f}" for label, ml in self.volumes_ml.items())
            parts.append(f"{self.total:.1f} mL" + (f" ({details})" if details and len(self.volumes_ml) > 1 else ""))
        if self.model_version:
            parts.append(f"model {self.model_version}")
        return ", ".join(parts) + "."


def new_uid() -> str:
    return "2.25." + str(uuid.uuid4().int)


def apply_fix_attributes(ds, ai_seg_sop_uid: str, reader: str) -> None:
    """Turn the SEG Slicer exported into a radiologist fix as agreed (plan 2.4): new UIDs, series 950,
    Manufacturer ich-triage-slicer, so the PACS export rule sends it to the gateway and never the AI SEG."""
    if getattr(ds, "Modality", "") != "SEG":
        raise ContractError("Only a SEG can be saved as a radiologist fix.")
    ds.SeriesInstanceUID = new_uid()
    ds.SOPInstanceUID = new_uid()
    if getattr(ds, "file_meta", None) is not None:
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.Manufacturer = FIX_MANUFACTURER
    ds.ManufacturerModelName = "ICH Triage"
    ds.SeriesNumber = FIX_SERIES_NUMBER
    ds.InstanceNumber = 1
    ds.SeriesDescription = "Radiologist correction"
    ds.ContentLabel = "RADIOLOGIST_FIX"
    # LO holds 64 characters, exactly the longest UID, so no prefix: the description is the corrected AI SEG.
    ds.ContentDescription = ai_seg_sop_uid
    ds.ContentCreatorName = reader


def _concept(item) -> tuple[str, str, str]:
    seq = getattr(item, "ConceptNameCodeSequence", None)
    if not seq:
        return "", "", ""
    code = seq[0]
    return str(getattr(code, "CodeValue", "")), str(getattr(code, "CodingSchemeDesignator", "")), str(getattr(code, "CodeMeaning", ""))


def _items(item):
    return getattr(item, "ContentSequence", None) or []


def _volume(item) -> float | None:
    values = getattr(item, "MeasuredValueSequence", None)
    if not values:
        return None
    value = values[0]
    units = getattr(value, "MeasurementUnitsCodeSequence", None)
    unit = str(units[0].CodeValue) if units else "ml"
    if unit not in _TO_ML:
        raise ContractError(f"The AI report gives a volume in {unit}, which the module does not know.")
    return float(value.NumericValue) * _TO_ML[unit]


def _suspected(item) -> bool | None:
    codes = getattr(item, "ConceptCodeSequence", None)
    if not codes:
        return None
    meaning = str(getattr(codes[0], "CodeMeaning", "")).strip().lower()
    return {"yes": True, "no": False}.get(meaning)


def parse_ai_report(ds) -> AiReport:
    """Read the AI SR (a pydicom Dataset). Duck-typed, so this module does not import pydicom."""
    if getattr(ds, "Manufacturer", "") != AI_MANUFACTURER:
        raise ContractError("This SR was not written by the AI worker.")
    versions = getattr(ds, "SoftwareVersions", "")  # str, or a MultiValue when there are several
    version = versions if isinstance(versions, str) else (versions[0] if versions else "")
    report = AiReport(model_version=str(version or model_version(str(getattr(ds, "SeriesDescription", "")))))

    def walk(items, group_label):
        for item in items:
            value_type = getattr(item, "ValueType", "")
            meaning = _concept(item)[2]
            if value_type == "CONTAINER":
                label = group_label
                for child in _items(item):
                    if getattr(child, "ValueType", "") == "TEXT" and _concept(child)[2] == "Tracking Identifier":
                        label = str(child.TextValue)
                walk(_items(item), label)
            elif value_type == "NUM" and _concept(item)[:2] == VOLUME_CODE and group_label:
                volume = _volume(item)
                if volume is None:
                    continue
                if group_label == TOTAL_GROUP:
                    report.total_ml = volume
                else:
                    report.volumes_ml[group_label] = volume
            elif value_type == "CODE" and meaning.lower() == SUSPECTED.lower():
                report.suspected = _suspected(item)

    walk(_items(ds), None)
    return report
