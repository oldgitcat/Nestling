"""End-to-end API tests with a clearly marked fake Substrate adapter and a
fake goose process (tests/support/fake_goose.py)."""

import time

from tests.conftest import requires_pg

from nestling import db as jobs

TERMINAL = {"succeeded", "failed", "cancelled"}


def wait_for(client, job_id, states, timeout=60.0):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = client.get(f"/api/jobs/{job_id}").json()
        if last["status"] in states:
            return last
        time.sleep(0.3)
    raise AssertionError(f"job {job_id} stuck in {last.get('status')}: {last}")


@requires_pg
def test_job_runs_end_to_end_and_cleans_up(client, services):
    response = client.post(
        "/api/jobs",
        data={"instruction": "Fasse die Datei zusammen."},
        files=[("files", ("notes.txt", b"Ein kurzer Text.", "text/plain"))],
    )
    assert response.status_code == 201, response.text
    job = response.json()

    done = wait_for(client, job["id"], TERMINAL)
    assert done["status"] == "succeeded", done
    assert "Zusammenfassung ok" in done["final_answer"]

    detail = client.get(f"/api/jobs/{job['id']}").json()
    outputs = [a for a in detail["artifacts"] if a["kind"] == "output"]
    assert [a["original_name"] for a in outputs] == ["summary.txt"]

    download = client.get(outputs[0]["url"])
    assert download.status_code == 200
    assert download.content == b"Zusammenfassung ok"
    assert "attachment" in download.headers["content-disposition"]
    assert download.headers["x-content-type-options"] == "nosniff"

    assert services.adapter.list_actors() == []


@requires_pg
def test_cancel_while_queued_prevents_start(client, monkeypatch):
    monkeypatch.setenv("FAKE_GOOSE_DELAY", "3")

    first = client.post("/api/jobs", data={"instruction": "erster"}).json()
    wait_for(client, first["id"], {"running"}, timeout=30)

    second = client.post("/api/jobs", data={"instruction": "zweiter"}).json()
    assert second["status"] in {"queued", "starting"}

    cancelled = client.post(f"/api/jobs/{second['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    wait_for(client, first["id"], {"succeeded"})


@requires_pg
def test_goose_error_fails_job_without_retry(client, monkeypatch):
    monkeypatch.setenv("FAKE_GOOSE_FAIL", "1")

    job = client.post("/api/jobs", data={"instruction": "fehlschlag"}).json()
    done = wait_for(client, job["id"], TERMINAL)
    assert done["status"] == "failed"
    assert done["error_code"] == "agent_failed"
    assert "goose exited with code 3" in done["error"]


@requires_pg
def test_timeout_stops_execution(client, services, monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient

    from nestling.app import create_app

    monkeypatch.setenv("FAKE_GOOSE_DELAY", "10")
    slow = replace(services.config, job_timeout_seconds=2)
    services.config = slow
    with TestClient(create_app(services)) as slow_client:
        job = slow_client.post("/api/jobs", data={"instruction": "langsam"}).json()
        done = wait_for(slow_client, job["id"], TERMINAL, timeout=60)
    assert done["status"] == "failed"
    assert done["error_code"] == "timeout"
    assert services.adapter.list_actors() == []


@requires_pg
def test_too_many_input_files_rejected(client):
    files = [("files", (f"f{i}.txt", b"x", "text/plain")) for i in range(11)]
    response = client.post("/api/jobs", data={"instruction": "zu viele"}, files=files)
    assert response.status_code == 400


@requires_pg
def test_empty_instruction_rejected(client):
    response = client.post("/api/jobs", data={"instruction": "   "})
    assert response.status_code == 400


@requires_pg
def test_replaying_enqueue_does_not_start_second_actor(client, services):
    from nestling import workflow

    job = client.post("/api/jobs", data={"instruction": "einmal"}).json()
    wait_for(client, job["id"], TERMINAL)
    created = len(services.adapter.created)

    workflow.enqueue_job(job["id"])
    time.sleep(2)
    assert len(services.adapter.created) == created
    assert services.adapter.list_actors() == []


@requires_pg
def test_ui_pages_render(client):
    job = client.post(
        "/api/jobs",
        data={"instruction": "<script>alert(1)</script>"},
    ).json()
    index = client.get("/")
    assert index.status_code == 200
    detail = client.get(f"/jobs/{job['id']}")
    assert detail.status_code == 200
    assert "<script>alert(1)</script>" not in detail.text
    assert "&lt;script&gt;" in detail.text


@requires_pg
def test_cleanup_ignores_running_jobs(services):
    """The reaper must never touch the microVM of a job that is still running."""
    job = services.store.create_job(
        instruction="laeuft",
        timeout_seconds=60,
        model_id="test-model",
        runner_image="test@sha256:0000",
        workflow_id="wf",
    )
    services.store.transition(
        job["id"], jobs.STARTING, started=True, cleanup_required=True
    )
    assert services.store.jobs_needing_cleanup() == []

    services.store.transition(job["id"], jobs.FAILED, ended=True)
    assert [row["id"] for row in services.store.jobs_needing_cleanup()] == [job["id"]]
