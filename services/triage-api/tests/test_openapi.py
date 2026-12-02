import json
from pathlib import Path

from triage_api.app import create_app


def test_the_published_openapi_file_is_current():
    published = json.loads((Path(__file__).resolve().parents[1] / "openapi.json").read_text())
    assert published == create_app("postgresql://unused").openapi(), \
        "regenerate it: python -m triage_api openapi > openapi.json"
