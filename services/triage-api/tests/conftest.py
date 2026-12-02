import os
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
import uvicorn
from fastapi.testclient import TestClient

from triage_api.app import create_app

# The schema belongs to the AI worker, which writes the jobs; the API is tested against that very schema.
SCHEMA = Path(__file__).resolve().parents[2] / "ai-worker" / "ai_worker" / "schema.sql"


@pytest.fixture
def database_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute(SCHEMA.read_text())
    return url


@pytest.fixture
def db(database_url):
    with psycopg.connect(database_url, autocommit=True) as conn:
        yield Db(conn)


@pytest.fixture
def client(database_url):
    with TestClient(create_app(database_url, heartbeat_seconds=0.5)) as client:
        yield client


@pytest.fixture
def server(database_url):
    """The app on a real port, for the event stream."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = uvicorn.Config(create_app(database_url, heartbeat_seconds=0.5), host="127.0.0.1", port=port,
                            log_level="warning")
    httpd = uvicorn.Server(config)
    thread = threading.Thread(target=httpd.run, daemon=True)
    thread.start()
    while not httpd.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    httpd.should_exit = True
    thread.join(5)


class Db:
    """Writes rows as the AI worker does."""

    def __init__(self, conn):
        self.conn = conn
        self.n = 0

    def job(self, study="1.2.1", state="DONE", finding=None, minutes_ago=0, **fields):
        self.n += 1
        row = {"kind": "AI", "series_instance_uid": f"{study}.{self.n}", "orthanc_series_id": f"o{self.n}",
               "study_instance_uid": study, "accession_number": f"ACC{study[-1]}", "state": state,
               "finding": finding, "received_at": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
               **fields}
        if state in ("DONE", "FAILED", "SKIPPED"):
            row.setdefault("finished_at", datetime.now(timezone.utc))
        if "volumes_ml" in row:
            row["volumes_ml"] = psycopg.types.json.Jsonb(row["volumes_ml"])
        names = ", ".join(row)
        values = ", ".join(f"%({k})s" for k in row)
        return self.conn.execute(f"INSERT INTO jobs ({names}) VALUES ({values}) RETURNING *", row).fetchone()

    def notify(self, study, event="result"):
        self.conn.execute("SELECT pg_notify('ai_events', %s)", (f'{{"event": "{event}", "study": "{study}"}}',))

    def heartbeat(self, seconds_ago=0, inference_up=True, version="v3"):
        self.conn.execute(
            """INSERT INTO worker_status VALUES ('w1', now() - make_interval(secs => %s), %s, %s)
               ON CONFLICT (worker_id) DO UPDATE SET updated_at = EXCLUDED.updated_at,
                   inference_up = EXCLUDED.inference_up, model_version = EXCLUDED.model_version""",
            (seconds_ago, inference_up, version))
