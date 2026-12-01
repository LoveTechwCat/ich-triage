"""What the PACS holds for one study, as agreed between the Clinical and AI inference sides.

The agreement is the "Clinical + AI Inference implementation plan", section 2, and the design pages
(Slicer + MONAI, section 3 and 5).
"""

from __future__ import annotations

from .dicomweb import SeriesSummary


class ContractError(Exception):
    """The study does not hold what the module needs. The message is shown to the user."""


def pick_ct_series(series: list[SeriesSummary]) -> SeriesSummary:
    """The CT series to read: the one with the most images, so a scout or a dose page is never picked."""
    cts = [s for s in series if s.modality == "CT"]
    if not cts:
        raise ContractError("The study has no CT series.")
    return max(cts, key=lambda s: s.instances or 0)
