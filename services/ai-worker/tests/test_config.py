import pytest

from ai_worker.config import ConfigError, load
from conftest import settings


def test_research_without_a_key_refuses_to_start():
    with pytest.raises(ConfigError, match="DEID_KEY"):
        settings(research_url="http://research:8042", deid_key="")


@pytest.mark.parametrize("rule, accession, selected", [
    ("none", "A1", False), ("", "A1", False), ("all", "A1", True), ("ALL", None, True),
    ("A1 A2", "A2", True), ("A1,A2", "A2", True), ("A1", "A3", False), ("A1", None, False),
])
def test_research_select(rule, accession, selected):
    config = settings(research_url="http://research:8042", deid_key="k", research_select=rule)
    assert config.research_selected(accession) is selected


def test_nothing_is_selected_without_a_research_server():
    assert not settings(research_select="all").research_selected("A1")


def test_the_model_name_and_server_come_from_the_infer_url():
    config = settings(ai_segment_url="http://mock-ai:8000/infer/hemorrhage_approved")
    assert (config.inference_base, config.model_name) == ("http://mock-ai:8000", "hemorrhage_approved")


@pytest.mark.parametrize("env, message", [
    ({"AI_SEGMENT_URL": "http://ai:8000/infer/x"}, "DATABASE_URL"),
    ({"DATABASE_URL": "x", "AI_SEGMENT_URL": "http://ai:8000/"}, "AI_SEGMENT_URL"),
    ({"DATABASE_URL": "x", "AI_SEGMENT_URL": "http://ai:8000/infer/x", "AI_LABEL_TABLE": "five"}, "AI_LABEL_TABLE"),
])
def test_bad_settings_are_refused(env, message):
    with pytest.raises(ConfigError, match=message):
        load(env)
