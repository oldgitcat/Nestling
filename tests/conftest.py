"""Test fixtures.

Database-backed tests need a PostgreSQL instance:

    NESTLING_TEST_POSTGRES_URL=postgresql://nestling:nestling@localhost:55432/nestling \
        .venv/bin/pytest -q

Without it those tests are skipped; the pure unit tests still run.
"""

import os
import time
from pathlib import Path

import pytest

PG_URL = os.environ.get("NESTLING_TEST_POSTGRES_URL", "")
if PG_URL:
    os.environ["NESTLING_POSTGRES_URL"] = PG_URL
    os.environ["NESTLING_DBOS_SYSTEM_DATABASE_URL"] = PG_URL
os.environ.setdefault("NESTLING_DBOS_CONSOLE_LOG_LEVEL", "WARNING")
os.environ.setdefault("NESTLING_S3_ACCESS_KEY", "test")
os.environ.setdefault("NESTLING_S3_SECRET_KEY", "test")

ROOT = Path(__file__).resolve().parent.parent
RUNNER_DIR = ROOT / "runner"
FAKE_GOOSE = Path(__file__).resolve().parent / "support" / "fake_goose.py"

requires_pg = pytest.mark.skipif(not PG_URL, reason="NESTLING_TEST_POSTGRES_URL not set")


@pytest.fixture(scope="session")
def config():
    from nestling.config import Config, RunnerProfile

    return Config(
        postgres_url=PG_URL or "postgresql://unused",
        dbos_system_database_url=PG_URL or "postgresql://unused",
        s3_endpoint="http://127.0.0.1:1",
        s3_bucket="test",
        s3_region="us-east-1",
        s3_access_key="x",
        s3_secret_key="x",
        atespace="nestling",
        runner_template="nestling-runner",
        runner_image="test@sha256:0000",
        kubectl_ate="kubectl-ate",
        kubeconfig="",
        substrate_namespace="ate-system",
        proxy_port_range=(20000, 21000),
        model_base_url="https://openrouter.ai/api/v1",
        model_id="test-model",
        model_credential_uri="ate-secret://k8s.io/default/nestling/openrouter-api-key/api-key",
        loki_url="",
        job_timeout_seconds=30,
        max_input_files=10,
        max_input_file_bytes=20 * 1024 * 1024,
        max_input_total_bytes=50 * 1024 * 1024,
        max_output_files=20,
        max_output_file_bytes=20 * 1024 * 1024,
        cleanup_interval_seconds=3600,
        job_concurrency=1,
        runner_profiles=(
            RunnerProfile(
                id="standard",
                label="Standard",
                template="nestling-runner",
                image="test@sha256:0000",
                description="Standard sandbox",
            ),
            RunnerProfile(
                id="rea",
                label="Reverse Engineering (REA)",
                template="nestling-runner-rea",
                image="rea@sha256:1111",
                description="REA sandbox",
            ),
        ),
        default_runner_profile="standard",
    )


@pytest.fixture()
def fake_goose(monkeypatch):
    # Run the fake through the interpreter: NESTLING_GOOSE_BIN is a command.
    monkeypatch.setenv("NESTLING_GOOSE_BIN", str(FAKE_GOOSE))
    return str(FAKE_GOOSE)


@pytest.fixture()
def services(config, fake_goose, tmp_path):
    from nestling import db as jobs
    from nestling.app import Services
    from nestling.loki import LokiPusher
    from tests.support.fake_substrate import FakeSubstrate
    from tests.support.objects import InMemoryObjects

    store = jobs.Store(config.postgres_url)
    store.init_schema()
    with store.connect() as conn:
        conn.execute("TRUNCATE jobs CASCADE")

    objects = InMemoryObjects()
    adapter = FakeSubstrate(RUNNER_DIR / "runner.py", RUNNER_DIR / "agent.py")
    yield Services(
        config=config,
        store=store,
        objects=objects,
        adapter=adapter,
        loki=LokiPusher(""),
    )
    # DBOS is process-global and outlives TestClient's lifespan. Quiesce any
    # workflow that a test intentionally left running before closing the
    # adapter or letting the next test truncate the tables.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        unfinished = store.unfinished()
        if not unfinished:
            break
        for job in unfinished:
            if not job["cancel_requested"]:
                store.request_cancel(job["id"])
        time.sleep(0.1)
    adapter.close()
    store.close()


@pytest.fixture()
def client(services):
    from fastapi.testclient import TestClient

    from nestling.app import create_app

    with TestClient(create_app(services)) as test_client:
        yield test_client
