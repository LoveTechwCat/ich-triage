"""Tests for ICHTriageLib.contract: what the module picks from a study's series."""

import pytest

from ICHTriageLib import contract
from ICHTriageLib.dicomweb import SeriesSummary


def test_pick_ct_series_takes_the_one_with_most_images():
    scout = SeriesSummary("2.25.1", "CT", 1, "Scout", instances=2)
    axial = SeriesSummary("2.25.2", "CT", 2, "AXIAL 5mm", instances=33)
    seg = SeriesSummary("2.25.3", "SEG", 900, instances=1)
    assert contract.pick_ct_series([scout, seg, axial]) == axial


def test_pick_ct_series_needs_a_ct():
    with pytest.raises(contract.ContractError, match="no CT"):
        contract.pick_ct_series([SeriesSummary("2.25.3", "SEG")])
