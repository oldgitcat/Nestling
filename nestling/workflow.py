"""Durable job workflow (DBOS Transact).

One workflow per job, executed by a queue with concurrency 1. Steps are
idempotent and the actor name is derived from the job id, so a worker restart
re-attaches to the existing microVM instead of starting a second one.

There is deliberately no automatic retry of agent work: a failed step fails
the job. DBOS recovery replays *completed* steps from its journal and resumes
the rest; it does not re-run the agent after a technical failure.
"""

from __future__ import annotations

import contextlib
import logging
import mimetypes
import os
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

import httpx
from dbos import DBOS, SetWorkflowID

from . import db as jobs
from . import telemetry
from .config import Config
from .loki import LokiPusher
from .runner_client import RunnerClient, RunnerError
from .substrate import SubstrateAdapter, actor_name_for
from .validation import runner_input_name

log = logging.getLogger(__name__)

DBOS_SYSTEM_DATABASE_URL = (
    os.environ.get("NESTLING_DBOS_SYSTEM_DATABASE_URL")
    or os.environ.get("NESTLING_POSTGRES_URL")
    or ""
)

DBOS_CONFIG = {
    "name": "nestling",
    "system_database_url": DBOS_SYSTEM_DATABASE_URL,
    "log_level": os.environ.get("NESTLING_DBOS_LOG_LEVEL", "INFO"),
    "console_log_level": os.environ.get("NESTLING_DBOS_CONSOLE_LOG_LEVEL", "INFO"),
}
DBOS(config=DBOS_CONFIG)
_instance_ready = True

# DBOS queues and the system database cannot be touched from an import that
# may already run inside an ASGI event loop (uvicorn imports the app inside
# the loop). The launch therefore happens once, from a worker thread, in the
# application lifespan.
JOB_QUEUE = None
_QUEUE_NAME = "nestling-jobs"
_started = False
MAX_STATUS_FAILURES = 5


def start(concurrency: int = 1) -> None:
    global JOB_QUEUE, _started, _instance_ready
    if _started:
        return
    if not _instance_ready:
        DBOS(config=DBOS_CONFIG)
        _instance_ready = True
    DBOS.launch()
    # Always upsert: changing the code must update the persisted queue config,
    # not silently keep the concurrency from the previous app version.
    JOB_QUEUE = DBOS.register_queue(
        _QUEUE_NAME,
        global_concurrency=concurrency,
        worker_concurrency=concurrency,
        on_conflict="always_update",
    )
    _started = True


def stop(timeout: int = 5) -> None:
    """Drain DBOS briefly so rolling updates do not abandon active work."""
    global JOB_QUEUE, _started, _instance_ready
    if _started:
        DBOS.destroy(workflow_completion_timeout_sec=timeout)
        _instance_ready = False
    JOB_QUEUE = None
    _started = False


class JobCancelled(Exception):
    pass


class JobTimeout(Exception):
    pass


class ObjectStoreLike(Protocol):
    def get_bytes(self, key: str) -> bytes: ...
    def put_stream(self, key: str, stream, size: int, media_type: str = ...) -> None: ...
    def delete_bytes(self, key: str) -> None: ...


@dataclass
class Services:
    config: Config
    store: jobs.Store
    objects: ObjectStoreLike
    adapter: SubstrateAdapter
    loki: LokiPusher | None = None


_services: Services | None = None


def configure_services(services: Services) -> None:
    global _services
    _services = services


def services() -> Services:
    if _services is None:
        raise RuntimeError("workflow services are not configured")
    return _services


def workflow_id_for(job_id: str) -> str:
    return f"nestling-job-{job_id}"


def output_object_key(job_id: str, name: str) -> str:
    """Deterministic object key so a recovered publish overwrites, not forks."""
    digest = uuid.uuid5(uuid.NAMESPACE_URL, f"nestling:{job_id}:{name}").hex
    return f"outputs/{job_id}/{digest}"


def enqueue_job(job_id: str) -> None:
    if JOB_QUEUE is None:
        raise RuntimeError("DBOS is not started")
    with SetWorkflowID(workflow_id_for(job_id), workflow_id_reuse_policy="return-existing"):
        JOB_QUEUE.enqueue(run_job_workflow, job_id)





# --------------------------------------------------------------------------
# steps
# --------------------------------------------------------------------------


@DBOS.step()
def _step_status(job_id: str, target: str, **fields) -> None:
    store = services().store
    job = store.get_job(job_id)
    if job is None or job["status"] in jobs.TERMINAL:
        return
    try:
        store.transition(job_id, target, **fields)
    except ValueError:
        # A concurrent cancellation or another terminal write wins.
        return


def _raise_if_cancelled(job_id: str) -> dict:
    """Return the job, or stop if it is gone, finished or cancel was requested."""
    store = services().store
    job = store.get_job(job_id)
    if job is None:
        raise RuntimeError(f"unknown job {job_id}")
    if job["status"] in jobs.TERMINAL or store.cancel_requested(job_id):
        raise JobCancelled()
    return job


def _cancel_quietly(runner: RunnerClient) -> None:
    with contextlib.suppress(httpx.HTTPError, RunnerError):
        runner.cancel()


def _relay_logs(runner: RunnerClient, job_id: str, offsets: dict[str, int]) -> None:
    """Forward new goose transcript bytes to Loki. Best effort only.

    Offsets advance only after Loki accepted the batch, so a temporary outage
    is retried on the next poll. A failed relay never fails the job.
    """
    loki = services().loki
    if loki is None or not loki.enabled:
        return
    for name in ("goose", "err"):
        try:
            data, next_offset = runner.logs(name, offsets.get(name, 0))
        except (httpx.HTTPError, RunnerError, ValueError):
            continue
        try:
            accepted = loki.push(job_id=job_id, stream=name, data=data)
        except Exception:
            # The relay is explicitly best effort and must never determine the
            # job outcome, even if a malformed transcript or Loki payload
            # surprises the label parser.
            log.warning("Loki relay failed for job %s stream %s", job_id, name, exc_info=True)
            continue
        if data:
            if accepted:
                offsets[name] = next_offset
        elif next_offset != offsets.get(name, 0):
            offsets[name] = next_offset


@DBOS.step()
def _step_create_actor(job_id: str) -> str:
    svc = services()
    job = _raise_if_cancelled(job_id)
    actor = actor_name_for(job_id)
    template = job.get("runner_template") or svc.config.default_profile.template
    svc.adapter.create_actor(actor, template=template)
    svc.store.set_runtime_ref(job_id, actor)
    profile = svc.config.profile(job.get("sandbox", "")) or svc.config.default_profile
    svc.adapter.apply_egress_policy(actor, profile.egress)
    return actor


@DBOS.step()
def _step_submit(job_id: str, actor: str) -> None:
    svc = services()
    job = _raise_if_cancelled(job_id)
    inputs = [a for a in svc.store.list_artifacts(job_id) if a["kind"] == "input"]

    endpoint = svc.adapter.open_proxy(actor)
    try:
        with RunnerClient(endpoint.base_url, timeout=180) as runner:
            state = runner.status()["state"]
            if state in ("running", "succeeded", "failed", "cancelled"):
                # An earlier attempt of this step already submitted the job.
                # Do not reset the workspace, just observe the existing run.
                return
            if state == "idle":
                runner.prepare(
                    instruction=job["instruction"],
                    model_base_url=svc.config.model_base_url,
                    model_id=job["model_id"],
                    timeout_seconds=job["timeout_seconds"],
                    max_output_files=svc.config.max_output_files,
                    max_output_file_bytes=svc.config.max_output_file_bytes,
                    traceparent=telemetry.traceparent(job_id),
                )
                uploaded: set[str] = set()
            else:  # "prepared": an earlier attempt died during the uploads
                uploaded = {item["name"] for item in runner.status().get("inputs", [])}
            for artifact in inputs:
                name = runner_input_name(artifact)
                if name in uploaded:
                    continue
                runner.upload_input(name, svc.objects.get_bytes(artifact["object_key"]))
            runner.start()
    finally:
        endpoint.close()


@DBOS.step()
def _step_wait(job_id: str, actor: str) -> dict:
    svc = services()
    job = _raise_if_cancelled(job_id)
    deadline = job["started_at"] + timedelta(seconds=job["timeout_seconds"])
    offsets = {"goose": 0, "err": 0}

    endpoint = svc.adapter.open_proxy(actor)
    try:
        with RunnerClient(endpoint.base_url, timeout=60) as runner:
            failures = 0
            while True:
                if svc.store.cancel_requested(job_id):
                    _cancel_quietly(runner)
                    raise JobCancelled()
                _relay_logs(runner, job_id, offsets)
                try:
                    state = runner.status()
                except httpx.TransportError:
                    # A single failed poll must not fail the job: the agent
                    # keeps running inside the sandbox.
                    failures += 1
                    if failures >= MAX_STATUS_FAILURES or jobs.now() > deadline:
                        raise
                    time.sleep(1)
                    continue
                failures = 0
                if state["state"] == "failed" and state.get("error") == "timeout":
                    # The runner enforces the same deadline from inside.
                    raise JobTimeout()
                if state["state"] in ("succeeded", "failed", "cancelled"):
                    state["log_offsets"] = dict(offsets)
                    return state
                if jobs.now() > deadline:
                    _cancel_quietly(runner)
                    raise JobTimeout()
                time.sleep(1)
    finally:
        with contextlib.suppress(Exception):
            with RunnerClient(endpoint.base_url, timeout=30) as runner:
                _relay_logs(runner, job_id, offsets)
        endpoint.close()


@DBOS.step()
def _step_publish(job_id: str, actor: str, log_offsets: dict[str, int] | None = None) -> dict:
    svc = services()
    endpoint = svc.adapter.open_proxy(actor)
    try:
        with RunnerClient(endpoint.base_url, timeout=180) as runner:
            if log_offsets is not None:
                _relay_logs(runner, job_id, log_offsets)
            state = runner.status()
            if state["state"] != "succeeded":
                return {"ok": False, "error": state.get("error") or "runner did not succeed"}
            existing = [
                artifact
                for artifact in svc.store.list_artifacts(job_id)
                if artifact["kind"] == "output"
            ]
            if existing:
                # The metadata transaction committed before a crash and the
                # step is being replayed. The published result is already
                # complete and must not be duplicated or rewritten.
                return {"ok": True, "answer": state.get("answer", "")}
            staged: list[dict] = []
            written: list[str] = []
            try:
                for output in state.get("outputs", []):
                    key = output_object_key(job_id, output["name"])
                    media_type = mimetypes.guess_type(output["name"])[0] or "application/octet-stream"
                    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as stream:
                        size = 0
                        for chunk in runner.iter_output(output["name"]):
                            size += len(chunk)
                            if size > svc.config.max_output_file_bytes:
                                raise RunnerError(
                                    f"output {output['name']!r} exceeds the configured limit"
                                )
                            stream.write(chunk)
                        stream.seek(0)
                        svc.objects.put_stream(key, stream, size, media_type=media_type)
                    written.append(key)
                    staged.append(
                        {
                            "job_id": job_id,
                            "kind": "output",
                            "object_key": key,
                            "original_name": output["name"],
                            "size_bytes": size,
                            "media_type": media_type,
                        }
                    )
                if len(staged) > svc.config.max_output_files:
                    raise RunnerError("runner returned too many output files")
                # Metadata and object staging fail together: a metadata error
                # rolls the uploaded objects back instead of orphaning them.
                svc.store.add_output_artifacts(staged)
            except Exception:
                for key in written:
                    with contextlib.suppress(Exception):
                        svc.objects.delete_bytes(key)
                raise
            return {"ok": True, "answer": state.get("answer", "")}
    finally:
        endpoint.close()


@DBOS.step()
def _step_cleanup(job_id: str, actor: str) -> None:
    svc = services()
    try:
        svc.adapter.delete_actor(actor)
    except Exception as exc:  # keep it visible and retry later
        svc.store.cleanup_failed(job_id, f"{type(exc).__name__}: {exc}")
        return
    svc.store.cleanup_done(job_id)


# --------------------------------------------------------------------------
# workflow
# --------------------------------------------------------------------------


@DBOS.workflow(max_recovery_attempts=1)
def run_job_workflow(job_id: str) -> str:
    actor = actor_name_for(job_id)
    trace_start = time.time_ns()
    report = None
    try:
        _step_status(job_id, jobs.STARTING, started=True, cleanup_required=True)
        actor = _step_create_actor(job_id)
        _step_status(job_id, jobs.RUNNING)
        _step_submit(job_id, actor)
        result = _step_wait(job_id, actor)
        report = result.get("telemetry")

        if result["state"] == jobs.SUCCEEDED:
            _step_status(job_id, jobs.PUBLISHING)
            published = _step_publish(job_id, actor, result.get("log_offsets"))
            if published["ok"]:
                _step_status(job_id, jobs.SUCCEEDED, answer=published["answer"], ended=True)
            else:
                _step_status(
                    job_id,
                    jobs.FAILED,
                    error=published["error"][:2000],
                    error_code="publish_failed",
                    ended=True,
                )
        elif result["state"] == "cancelled":
            _step_status(job_id, jobs.CANCELLED, error="cancelled", error_code="cancelled", ended=True)
        else:
            _step_status(
                job_id,
                jobs.FAILED,
                error=(result.get("error") or "runner failed")[:2000],
                error_code="agent_failed",
                ended=True,
            )
    except JobCancelled:
        _step_status(job_id, jobs.CANCELLED, error="cancelled", error_code="cancelled", ended=True)
    except JobTimeout:
        _step_status(job_id, jobs.FAILED, error="timeout", error_code="timeout", ended=True)
    except Exception as exc:
        _step_status(
            job_id,
            jobs.FAILED,
            error=f"{type(exc).__name__}: {exc}"[:2000],
            error_code="internal",
            ended=True,
        )
    finally:
        try:
            _step_cleanup(job_id, actor)
        finally:
            if telemetry.traceparent(job_id) is not None:
                state, model = "unknown", ""
                with contextlib.suppress(Exception):
                    record = services().store.get_job(job_id)
                    if record:
                        state, model = record["status"], record["model_id"]
                telemetry.export_job(job_id, trace_start, state, report, model=model)
    return job_id
