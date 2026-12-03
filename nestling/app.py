"""FastAPI application: server-rendered UI plus a small JSON API."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

import dbos
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import db as jobs
from . import telemetry, workflow
from .config import Config, load_config
from .loki import LokiPusher
from .security import is_cross_site_request
from .storage import ObjectStore
from .substrate import KubectlAteAdapter, SubstrateAdapter, actor_name_for
from .validation import content_disposition, safe_display_name

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Environment(
    loader=FileSystemLoader(str(BASE_DIR / "templates")),
    autoescape=select_autoescape(["html"]),
)
SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
JOB_POST_PATHS = {"/jobs", "/api/jobs"}
MAX_MULTIPART_OVERHEAD = 1024 * 1024
log = logging.getLogger(__name__)


@dataclass
class PendingUpload:
    original: str
    media_type: str
    stream: object
    size: int


@dataclass
class Services:
    config: Config
    store: jobs.Store
    objects: ObjectStore
    adapter: SubstrateAdapter
    loki: LokiPusher


def build_services(config: Config, adapter: SubstrateAdapter | None = None) -> Services:
    store = jobs.Store(config.postgres_url)
    objects = ObjectStore(
        endpoint=config.s3_endpoint,
        bucket=config.s3_bucket,
        region=config.s3_region,
        access_key=config.s3_access_key,
        secret_key=config.s3_secret_key,
    )
    if adapter is None:
        adapter = KubectlAteAdapter(
            kubectl_ate=config.kubectl_ate,
            atespace=config.atespace,
            template=config.default_profile.template,
            model_host=config.model_host,
            model_port=config.model_port,
            model_tls=config.model_tls,
            credential_uri=config.model_credential_uri,
            kubeconfig=config.kubeconfig,
        )
    return Services(
        config=config,
        store=store,
        objects=objects,
        adapter=adapter,
        loki=LokiPusher(config.loki_url),
    )


def create_app(services: Services | None = None) -> FastAPI:
    config = services.config if services else load_config()
    owns_services = services is None
    svc = services or build_services(config)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        svc.store.init_schema()
        svc.objects.ensure_bucket()
        workflow.configure_services(
            workflow.Services(
                config=svc.config,
                store=svc.store,
                objects=svc.objects,
                adapter=svc.adapter,
                loki=svc.loki,
            )
        )
        await asyncio.to_thread(workflow.start, svc.config.job_concurrency)
        stop = threading.Event()
        reaper = threading.Thread(
            target=_reconcile_loop, args=(svc, stop), daemon=True, name="nestling-reaper"
        )
        reaper.start()
        app.state.reaper_stop = stop
        try:
            yield
        finally:
            stop.set()
            reaper.join(timeout=5)
            with contextlib.suppress(Exception):
                workflow.stop(timeout=5)
            if owns_services:
                svc.store.close()
            svc.loki.close()

    app = FastAPI(title="Nestling", lifespan=lifespan)
    app.state.services = svc
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    # Bound the whole request, including multipart parsing, buffered bytes,
    # database writes and object uploads. A job request must not release its
    # slot while it is still holding up to max_input_total_bytes in memory.
    upload_gate = asyncio.Semaphore(4)

    @app.middleware("http")
    async def protect_request(request: Request, call_next):
        if request.method not in SAFE_METHODS and is_cross_site_request(request):
            return JSONResponse({"detail": "cross-site request rejected"}, status_code=403)
        path = request.url.path
        if request.method == "POST" and path in JOB_POST_PATHS:
            length = request.headers.get("content-length")
            if length:
                try:
                    too_large = int(length) > config.max_input_total_bytes + MAX_MULTIPART_OVERHEAD
                except ValueError:
                    return JSONResponse({"detail": "invalid content length"}, status_code=400)
                if too_large:
                    return JSONResponse({"detail": "request body too large"}, status_code=413)
            async with upload_gate:
                return await call_next(request)
        return await call_next(request)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz():
        checks = {
            "database": svc.store.ping(),
            "storage": svc.objects.ready(),
        }
        if not all(checks.values()):
            raise HTTPException(status_code=503, detail=checks)
        return {"status": "ready", **checks}

    @app.get("/metrics")
    def metrics():
        snapshot = svc.store.metrics_snapshot()
        lines = [
            "# HELP nestling_jobs Current jobs by status.",
            "# TYPE nestling_jobs gauge",
        ]
        for status, count in sorted(snapshot["statuses"].items()):
            lines.append(f'nestling_jobs{{status="{status}"}} {count}')
        lines.extend(
            [
                "# HELP nestling_oldest_queued_seconds Age of the oldest queued job.",
                "# TYPE nestling_oldest_queued_seconds gauge",
                f"nestling_oldest_queued_seconds {snapshot['oldest_queued_seconds']:.3f}",
                "# HELP nestling_cleanup_errors Jobs with an unresolved cleanup error.",
                "# TYPE nestling_cleanup_errors gauge",
                f"nestling_cleanup_errors {snapshot['cleanup_errors']}",
                "# HELP nestling_terminal_jobs_last_hour Terminal jobs in the last hour.",
                "# TYPE nestling_terminal_jobs_last_hour gauge",
                f"nestling_terminal_jobs_last_hour {snapshot['terminal_last_hour']}",
            ]
        )
        return PlainTextResponse("\n".join(lines) + "\n")

    # -- helpers -----------------------------------------------------------

    def render(request: Request, template: str, **context) -> HTMLResponse:
        context.setdefault("request", request)
        return HTMLResponse(TEMPLATES.get_template(template).render(**context))

    def job_logs_url(job_id) -> str | None:
        """Browser-facing Grafana link; the dashboard selects the job by id."""
        if not config.grafana_url:
            return None
        query = urlencode(
            {
                "var-job_id": str(job_id),
                # The job id filter narrows this to one archived transcript;
                # the range covers the 7-day Loki retention.
                "from": "now-7d",
                "to": "now",
            }
        )
        base = config.grafana_url.rstrip("/")
        return f"{base}/d/{config.grafana_logs_dashboard}?{query}"

    def job_trace_url(job_id) -> str | None:
        """Grafana trace dashboard URL; the trace id is deterministic for a job."""
        if not config.grafana_url or not os.environ.get("NESTLING_OTLP_TRACES_URL"):
            return None
        trace_id, _ = telemetry.trace_ids(str(job_id))
        return telemetry.grafana_trace_url(
            config.grafana_url, config.grafana_trace_dashboard, trace_id
        )

    def job_or_404(job_id: str) -> dict:
        try:
            job = svc.store.get_job(uuid.UUID(job_id))
        except ValueError:
            raise HTTPException(status_code=404, detail="job not found")
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job

    async def read_uploads(files: list[UploadFile]) -> list[PendingUpload]:
        if len(files) > config.max_input_files:
            raise HTTPException(status_code=400, detail="too many input files")
        collected: list[PendingUpload] = []
        total = 0
        for upload in files:
            if not upload.filename:
                continue
            original = safe_display_name(upload.filename)
            media_type = upload.content_type or "application/octet-stream"
            try:
                upload.file.seek(0, 2)
                size = upload.file.tell()
                upload.file.seek(0)
            except (OSError, AttributeError):
                raise HTTPException(status_code=400, detail=f"cannot read upload: {original}")
            total += size
            if size > config.max_input_file_bytes:
                raise HTTPException(status_code=413, detail=f"file too large: {original}")
            if total > config.max_input_total_bytes:
                raise HTTPException(status_code=413, detail="inputs exceed the total limit")
            collected.append(PendingUpload(original, media_type, upload.file, size))
        return collected

    def resolve_profile(profile_id: str):
        profile = config.profile(profile_id) if profile_id else config.default_profile
        if profile is None:
            raise HTTPException(status_code=400, detail="unknown sandbox")
        return profile

    def create_job(
        instruction: str, uploads: list[PendingUpload], sandbox: str = ""
    ) -> dict:
        instruction = (instruction or "").strip()
        if not instruction:
            raise HTTPException(status_code=400, detail="instruction must not be empty")
        profile = resolve_profile(sandbox)
        job_id = uuid.uuid4()
        job = svc.store.create_job(
            instruction=instruction,
            timeout_seconds=config.job_timeout_seconds,
            model_id=config.model_id,
            runner_image=profile.image,
            runner_template=profile.template,
            sandbox=profile.id,
            workflow_id=workflow.workflow_id_for(str(job_id)),
            job_id=job_id,
        )
        stored: list[str] = []
        staged: list[dict] = []
        try:
            for upload in uploads:
                key = f"inputs/{job['id']}/{uuid.uuid4().hex}"
                upload.stream.seek(0)
                svc.objects.put_stream(
                    key, upload.stream, upload.size, media_type=upload.media_type
                )
                stored.append(key)
                staged.append(
                    {
                        "job_id": job["id"],
                        "kind": "input",
                        "object_key": key,
                        "original_name": upload.original,
                        "size_bytes": upload.size,
                        "media_type": upload.media_type,
                    }
                )
            # Input metadata is committed atomically only after every object is
            # in storage. A later failure must not leave rows pointing at keys
            # that the rollback deleted.
            svc.store.add_artifacts(staged)
        except Exception as exc:
            for key in stored:
                with contextlib.suppress(Exception):
                    svc.objects.delete_bytes(key)
            with contextlib.suppress(Exception):
                svc.store.transition(
                    job["id"], jobs.FAILED, error=f"input storage failed: {exc}", ended=True
                )
            raise HTTPException(status_code=500, detail="could not store inputs") from exc
        try:
            workflow.enqueue_job(str(job["id"]))
        except Exception as exc:
            with contextlib.suppress(Exception):
                svc.store.transition(
                    job["id"], jobs.FAILED, error=f"could not enqueue job: {exc}", ended=True
                )
            raise HTTPException(status_code=500, detail="could not start job") from exc
        return svc.store.get_job(job["id"])

    # -- UI ----------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(
        request: Request,
        q: str = "",
        status: str = "",
        limit: int = 50,
        offset: int = 0,
    ):
        limit = max(1, min(limit, 200))
        offset = max(0, offset)
        jobs = svc.store.list_jobs(limit=limit, offset=offset, status=status or None, query=q or None)

        def page_url(new_offset: int) -> str:
            values = {"limit": limit, "offset": new_offset}
            if q:
                values["q"] = q
            if status:
                values["status"] = status
            return f"/?{urlencode(values)}"

        return render(
            request,
            "index.html",
            jobs=jobs,
            logs_url_for=job_logs_url,
            trace_url_for=job_trace_url,
            runner_profiles=config.profiles,
            default_profile=config.default_profile.id,
            q=q,
            status=status,
            limit=limit,
            offset=offset,
            previous_url=page_url(max(0, offset - limit)) if offset > 0 else None,
            next_url=page_url(offset + limit) if len(jobs) == limit else None,
            excerpt=lambda text: (text[:120] + "\u2026") if len(text) > 120 else text,
        )

    @app.post("/jobs")
    async def create_job_form(
        instruction: str = Form(default=""),
        sandbox: str = Form(default=""),
        files: list[UploadFile] = File(default=[]),
    ):
        uploads = await read_uploads([f for f in files if f.filename])
        job = await asyncio.to_thread(create_job, instruction, uploads, sandbox)
        return RedirectResponse(url=f"/jobs/{job['id']}", status_code=303)

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_detail(request: Request, job_id: str):
        job = job_or_404(job_id)
        artifacts = svc.store.list_artifacts(job["id"])
        profile = config.profile(job.get("sandbox", "")) or config.default_profile
        return render(
            request,
            "job.html",
            job=job,
            sandbox_label=profile.label,
            inputs=[a for a in artifacts if a["kind"] == "input"],
            outputs=[a for a in artifacts if a["kind"] == "output"],
            terminal=job["status"] in jobs.TERMINAL,
            cancellable=job["status"] in {jobs.QUEUED, jobs.STARTING, jobs.RUNNING},
            active=job["status"] in {jobs.QUEUED, jobs.STARTING, jobs.RUNNING, jobs.PUBLISHING},
            logs_url=job_logs_url(job["id"]),
            trace_url=job_trace_url(job["id"]),
            trace_id=telemetry.trace_ids(str(job["id"]))[0],
        )

    @app.post("/jobs/{job_id}/cancel")
    def cancel_job_form(job_id: str):
        job = job_or_404(job_id)
        cancel(job)
        return RedirectResponse(url=f"/jobs/{job_id}", status_code=303)

    # -- JSON API ----------------------------------------------------------

    @app.get("/api/jobs")
    def api_list(
        q: str = "",
        status: str = "",
        limit: int = 50,
        offset: int = 0,
    ):
        limit = max(1, min(limit, 200))
        offset = max(0, offset)
        return [
            _public(job)
            for job in svc.store.list_jobs(
                limit=limit, offset=offset, status=status or None, query=q or None
            )
        ]

    @app.post("/api/jobs")
    async def api_create(
        instruction: str = Form(default=""),
        sandbox: str = Form(default=""),
        files: list[UploadFile] = File(default=[]),
    ):
        uploads = await read_uploads([f for f in files if f.filename])
        job = await asyncio.to_thread(create_job, instruction, uploads, sandbox)
        return JSONResponse(_public(job), status_code=201)

    @app.get("/api/jobs/{job_id}")
    def api_get(job_id: str):
        job = job_or_404(job_id)
        payload = _public(job)
        payload["artifacts"] = [_public_artifact(a) for a in svc.store.list_artifacts(job["id"])]
        return payload

    @app.get("/api/jobs/{job_id}/transcript")
    def api_transcript(job_id: str):
        job = job_or_404(job_id)
        lines = svc.loki.query_job(str(job["id"])) if svc.loki else []
        return {"lines": lines}

    @app.post("/api/jobs/{job_id}/cancel")
    def api_cancel(job_id: str):
        job = job_or_404(job_id)
        cancel(job)
        return _public(job_or_404(job_id))

    @app.get("/api/jobs/{job_id}/artifacts/{artifact_id}")
    def api_download(job_id: str, artifact_id: str):
        job = job_or_404(job_id)
        try:
            artifact = svc.store.get_artifact(job["id"], uuid.UUID(artifact_id))
        except ValueError:
            artifact = None
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return download(artifact)

    @app.get("/jobs/{job_id}/artifacts/{artifact_id}")
    def ui_download(job_id: str, artifact_id: str):
        job = job_or_404(job_id)
        try:
            artifact = svc.store.get_artifact(job["id"], uuid.UUID(artifact_id))
        except ValueError:
            artifact = None
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return download(artifact)

    # -- shared behaviour --------------------------------------------------

    def cancel(job: dict) -> None:
        if job["status"] in jobs.TERMINAL:
            raise HTTPException(status_code=409, detail="job already finished")
        if job["status"] == jobs.PUBLISHING:
            # Outputs are already being transferred; a half-published result
            # is worse than letting the job finish.
            raise HTTPException(status_code=409, detail="job is finishing")
        svc.store.request_cancel(job["id"])
        if job["status"] == jobs.QUEUED:
            # Nothing was started yet, so the workflow can be dropped entirely.
            try:
                dbos.DBOS.cancel_workflow(workflow.workflow_id_for(str(job["id"])))
            except Exception:
                pass
            svc.store.transition(
                job["id"], jobs.CANCELLED, error="cancelled", error_code="cancelled", ended=True
            )

    def download(artifact: dict) -> StreamingResponse:
        headers = {
            "Content-Disposition": content_disposition(artifact["original_name"]),
            "X-Content-Type-Options": "nosniff",
        }
        return StreamingResponse(
            svc.objects.iter_bytes(artifact["object_key"]),
            media_type="application/octet-stream",
            headers=headers,
        )

    return app


def _public(job: dict) -> dict:
    return {
        "id": str(job["id"]),
        "instruction": job["instruction"],
        "status": job["status"],
        "created_at": _iso(job["created_at"]),
        "started_at": _iso(job["started_at"]),
        "ended_at": _iso(job["ended_at"]),
        "timeout_seconds": job["timeout_seconds"],
        "model_id": job["model_id"],
        "sandbox": job.get("sandbox", "standard"),
        "runner_image": job["runner_image"],
        "runtime_ref": job["runtime_ref"],
        "trace_id": telemetry.trace_ids(str(job["id"]))[0],
        "final_answer": job["final_answer"],
        "error": job["error"],
        "error_code": job["error_code"],
    }


def _public_artifact(artifact: dict) -> dict:
    return {
        "id": str(artifact["id"]),
        "kind": artifact["kind"],
        "original_name": artifact["original_name"],
        "size_bytes": artifact["size_bytes"],
        "media_type": artifact["media_type"],
        "url": f"/api/jobs/{artifact['job_id']}/artifacts/{artifact['id']}",
    }


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _purge_expired_jobs(svc: Services) -> None:
    if svc.config.job_retention_days <= 0:
        return
    cutoff = jobs.now() - timedelta(days=svc.config.job_retention_days)
    for job in svc.store.expired_jobs(cutoff):
        try:
            for artifact in svc.store.list_artifacts(job["id"]):
                svc.objects.delete_bytes(artifact["object_key"])
            svc.store.delete_job(job["id"])
        except Exception as exc:
            log.warning("retention failed for job %s: %s", job["id"], exc)


def _reconcile_once(svc: Services) -> None:
    """Retry cleanup, then remove resources no live job owns."""
    for job in svc.store.jobs_needing_cleanup():
        actor = job["runtime_ref"] or actor_name_for(str(job["id"]))
        try:
            svc.adapter.delete_actor(actor)
        except Exception as exc:
            svc.store.cleanup_failed(job["id"], f"{type(exc).__name__}: {exc}")
        else:
            svc.store.cleanup_done(job["id"])
    active = {actor_name_for(str(j["id"])) for j in svc.store.unfinished()}
    for actor in svc.adapter.list_actors():
        if not actor.startswith("nestling-job-"):
            continue
        try:
            job_id = uuid.UUID(actor.removeprefix("nestling-job-"))
        except ValueError:
            continue
        if actor in active:
            continue
        job = svc.store.get_job(job_id)
        if job is None or job["status"] in jobs.TERMINAL:
            svc.adapter.delete_actor(actor)
    _purge_expired_jobs(svc)


def _reconcile_loop(svc: Services, stop: threading.Event) -> None:
    """Run cleanup on the elected replica, with a held PostgreSQL lock."""
    lock_conn = None
    try:
        while not stop.wait(svc.config.cleanup_interval_seconds):
            if lock_conn is None:
                lock_conn = svc.store.try_reaper_lock()
                if lock_conn is None:
                    continue
            try:
                _reconcile_once(svc)
            except Exception:
                log.exception("cleanup pass failed")
                svc.store.release_reaper_lock(lock_conn)
                lock_conn = None
    finally:
        if lock_conn is not None:
            svc.store.release_reaper_lock(lock_conn)
