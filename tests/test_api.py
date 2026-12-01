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
def test_cross_site_job_creation_is_rejected(client, services):
    response = client.post(
        "/api/jobs",
        data={"instruction": "csr"},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert response.status_code == 403
    assert services.store.list_jobs() == []

    same_origin = client.post(
        "/api/jobs",
        data={"instruction": "same origin"},
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
    )
    assert same_origin.status_code == 201
    wait_for(client, same_origin.json()["id"], TERMINAL)


@requires_pg
def test_input_storage_failure_leaves_no_artifact_metadata(client, services, monkeypatch):
    calls = []
    original = services.objects.put_bytes

    def fail_second(key, data, media_type="application/octet-stream"):
        calls.append(key)
        if len(calls) == 2:
            raise RuntimeError("storage unavailable")
        original(key, data, media_type=media_type)

    monkeypatch.setattr(services.objects, "put_bytes", fail_second)
    response = client.post(
        "/api/jobs",
        data={"instruction": "zwei Dateien"},
        files=[
            ("files", ("one.txt", b"one", "text/plain")),
            ("files", ("two.txt", b"two", "text/plain")),
        ],
    )

    assert response.status_code == 500
    jobs = services.store.list_jobs()
    assert len(jobs) == 1
    assert jobs[0]["status"] == "failed"
    assert jobs[0]["ended_at"] is not None
    assert services.store.list_artifacts(jobs[0]["id"]) == []
    assert services.objects.data == {}


@requires_pg
def test_publish_metadata_failure_removes_staged_objects(client, services, monkeypatch):
    def fail_metadata(_rows):
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr(services.store, "add_output_artifacts", fail_metadata)
    job = client.post("/api/jobs", data={"instruction": "publish rollback"}).json()

    done = wait_for(client, job["id"], TERMINAL)
    assert done["status"] == "failed"
    assert done["error_code"] == "internal"
    assert not any(key.startswith("outputs/") for key in services.objects.data)


@requires_pg
def test_output_artifact_metadata_is_idempotent(services):
    job = services.store.create_job(
        instruction="publish",
        timeout_seconds=60,
        model_id="test-model",
        runner_image="test@sha256:0000",
        workflow_id="wf-output",
    )
    rows = [
        {
            "job_id": job["id"],
            "kind": "output",
            "object_key": "outputs/one",
            "original_name": "one.txt",
            "size_bytes": 1,
            "media_type": "text/plain",
        }
    ]

    assert services.store.add_output_artifacts(rows) is True
    assert services.store.add_output_artifacts(rows) is False
    artifacts = services.store.list_artifacts(job["id"])
    assert [item["original_name"] for item in artifacts] == ["one.txt"]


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
