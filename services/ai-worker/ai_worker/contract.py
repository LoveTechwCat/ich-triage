"""Values fixed by the contract between the Clinical and AI inference sides (implementation plan, section 2)."""
from dataclasses import dataclass

from pydicom.sr.coding import Code

ALGORITHM_NAME = "ich-segmentation"
MANUFACTURER = "medical-ai"
FIX_MANUFACTURER = "ich-triage-slicer"
SEG_SERIES_NUMBER = 900
SR_SERIES_NUMBER = 901
SEG_DESCRIPTION = "AI hemorrhage {version}"
SR_DESCRIPTION = "AI hemorrhage report {version}"

MIN_SLICES = 10
UNCOMPRESSED = ("1.2.840.10008.1.2", "1.2.840.10008.1.2.1")

TOTAL_GROUP = "All hemorrhage"
ICH_SUSPECTED = Code("ICHSUSP", "99ICH", "ICH suspected")
MILLILITER = Code("ml", "UCUM", "milliliter")


@dataclass(frozen=True)
class Label:
    value: int
    segment_label: str
    code: str


# Mask value -> Segment Label -> Triage API short code. "subtypes" follows CT-ICH and is a placeholder until the
# AI team delivers its label table (decision 7.3).
LABEL_TABLES = {
    "binary": (Label(1, "Hemorrhage", "HEMORRHAGE"),),
    "subtypes": (
        Label(1, "Intraventricular hemorrhage", "IVH"),
        Label(2, "Intraparenchymal hemorrhage", "IPH"),
        Label(3, "Subarachnoid hemorrhage", "SAH"),
        Label(4, "Epidural hemorrhage", "EDH"),
        Label(5, "Subdural hemorrhage", "SDH"),
    ),
}
