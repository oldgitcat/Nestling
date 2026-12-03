"""PostgreSQL persistence: job and artifact metadata.

Large file contents never go here; only metadata and object keys.
"""

import contextlib
import uuid
from datetime import datetime, timezone
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

QUEUED = "queued"
STARTING = "starting"
RUNNING = "running"
PUBLISHING = "publishing"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"

TERMINAL = {SUCCEEDED, FAILED, CANCELLED}

ALLOWED_TRANSITIONS = {
    # Job creation can fail before the workflow starts (input storage or
    # enqueue), and a recovered workflow can fail before its first status step
    # commits. Both cases must be able to record a terminal failure.
    QUEUED: {STARTING, FAILED, CANCELLED},
    STARTING: {RUNNING, FAILED, CANCELLED},
    RUNNING: {PUBLISHING, FAILED, CANCELLED},
    PUBLISHING: {SUCCEEDED, FAILED, CANCELLED},
    SUCCEEDED: set(),
    FAILED: set(),
    CANCELLED: set(),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id                uuid PRIMARY KEY,
    instruction       text NOT NULL,
    status            text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    started_at        timestamptz,
    ended_at          timestamptz,
    timeout_seconds   integer NOT NULL,
    runtime_ref       text,
    model_id          text NOT NULL,
    runner_image      text NOT NULL,
    runner_template   text NOT NULL DEFAULT '',
    sandbox           text NOT NULL DEFAULT 'standard',
    final_answer      text,
    error             text,
    error_code        text,
    cancel_requested  boolean NOT NULL DEFAULT false,
    workflow_id       text NOT NULL,
    cleanup_required  boolean NOT NULL DEFAULT false,
    cleanup_error     text
);

CREATE TABLE IF NOT EXISTS artifacts (
    id             uuid PRIMARY KEY,
    job_id         uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kind           text NOT NULL CHECK (kind IN ('input', 'output')),
    object_key     text NOT NULL,
    original_name  text NOT NULL,
    size_bytes     bigint NOT NULL,
    media_type     text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS runner_template text NOT NULL DEFAULT '';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS sandbox text NOT NULL DEFAULT 'standard';

CREATE INDEX IF NOT EXISTS jobs_status_idx ON jobs (status);
CREATE INDEX IF NOT EXISTS artifacts_job_idx ON artifacts (job_id, kind);
"""


def now() -> datetime:
    return datetime.now(timezone.utc)


def can_transition(current: str, target: str) -> bool:
    return target in ALLOWED_TRANSITIONS.get(current, set())


class Store:
    def __init__(self, url: str, *, pool_size: int = 8) -> None:
        self.url = url
        self.pool = ConnectionPool(
            url,
            min_size=1,
            max_size=pool_size,
            timeout=10,
            kwargs={"row_factory": dict_row},
            open=False,
        )
        self._opened = False

    def close(self) -> None:
        if self._opened and not self.pool.closed:
            self.pool.close()
        self._opened = False

    @contextlib.contextmanager
    def connect(self) -> Iterator[psycopg.Connection]:
        if not self._opened:
            self.pool.open()
            self._opened = True
        with self.pool.connection() as conn:
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def ping(self) -> bool:
        try:
            with self.connect() as conn:
                conn.execute("SELECT 1")
            return True
        except Exception:
            return False

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.execute(SCHEMA)

    # -- jobs --------------------------------------------------------------

    def create_job(
        self,
        *,
        instruction: str,
        timeout_seconds: int,
        model_id: str,
        runner_image: str,
        workflow_id: str,
        job_id: uuid.UUID | None = None,
        runner_template: str = "",
        sandbox: str = "standard",
    ) -> dict[str, Any]:
        job_id = job_id or uuid.uuid4()
        with self.connect() as conn:
            row = conn.execute(
                """
                INSERT INTO jobs (
                    id, instruction, status, timeout_seconds, model_id,
                    runner_image, runner_template, sandbox, workflow_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    job_id,
                    instruction,
                    QUEUED,
                    timeout_seconds,
                    model_id,
                    runner_image,
                    runner_template,
                    sandbox,
                    workflow_id,
                ),
            ).fetchone()
        return row

    def get_job(self, job_id: uuid.UUID | str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()

    def list_jobs(
        self,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        where = []
        params: list[Any] = []
        if status:
            where.append("status = %s")
            params.append(status)
        if query:
            where.append("instruction ILIKE %s")
            params.append(f"%{query}%")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        params.extend([limit, offset])
        with self.connect() as conn:
            return conn.execute(
                f"SELECT * FROM jobs {clause} ORDER BY created_at DESC LIMIT %s OFFSET %s",
                params,
            ).fetchall()

    def transition(
        self,
        job_id: uuid.UUID | str,
        target: str,
        *,
        answer: str | None = None,
        error: str | None = None,
        error_code: str | None = None,
        started: bool = False,
        ended: bool = False,
        cleanup_required: bool | None = None,
    ) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT status FROM jobs WHERE id = %s FOR UPDATE", (job_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown job {job_id}")
            current = row["status"]
            if current != target and not can_transition(current, target):
                raise ValueError(f"invalid transition {current} -> {target}")
            if current == target:
                return conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()
            updates = ["status = %s"]
            params: list[Any] = [target]
            if answer is not None:
                updates.append("final_answer = %s")
                params.append(answer)
            if error is not None:
                updates.append("error = %s")
                params.append(error)
            if error_code is not None:
                updates.append("error_code = %s")
                params.append(error_code)
            if started:
                updates.append("started_at = now()")
            if ended:
                updates.append("ended_at = now()")
            if cleanup_required is not None:
                updates.append("cleanup_required = %s")
                params.append(cleanup_required)
            params.append(job_id)
            return conn.execute(
                f"UPDATE jobs SET {', '.join(updates)} WHERE id = %s RETURNING *", params
            ).fetchone()

    def set_runtime_ref(self, job_id: uuid.UUID | str, runtime_ref: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE jobs SET runtime_ref = %s WHERE id = %s", (runtime_ref, job_id))

    def request_cancel(self, job_id: uuid.UUID | str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return conn.execute(
                "UPDATE jobs SET cancel_requested = true WHERE id = %s RETURNING *", (job_id,)
            ).fetchone()

    def cancel_requested(self, job_id: uuid.UUID | str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT cancel_requested FROM jobs WHERE id = %s", (job_id,)).fetchone()
        return bool(row and row["cancel_requested"])

    def unfinished(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM jobs WHERE status IN (%s, %s, %s, %s)", (QUEUED, STARTING, RUNNING, PUBLISHING)
            ).fetchall()

    def metrics_snapshot(self) -> dict[str, Any]:
        with self.connect() as conn:
            statuses = {
                row["status"]: row["count"]
                for row in conn.execute(
                    "SELECT status, count(*) AS count FROM jobs GROUP BY status"
                ).fetchall()
            }
            oldest = conn.execute(
                "SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(created_at)), 0) AS age "
                "FROM jobs WHERE status = %s",
                (QUEUED,),
            ).fetchone()["age"]
            cleanup_errors = conn.execute(
                "SELECT count(*) AS count FROM jobs WHERE cleanup_error IS NOT NULL"
            ).fetchone()["count"]
            failures = conn.execute(
                "SELECT count(*) AS count FROM jobs WHERE status IN (%s, %s) "
                "AND ended_at > now() - interval '1 hour'",
                (FAILED, CANCELLED),
            ).fetchone()["count"]
        return {
            "statuses": statuses,
            "oldest_queued_seconds": float(oldest or 0),
            "cleanup_errors": int(cleanup_errors),
            "terminal_last_hour": int(failures),
        }

    def expired_jobs(self, before: datetime, limit: int = 100) -> list[dict[str, Any]]:
        """Terminal jobs whose cleanup is complete and retention has elapsed."""
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT * FROM jobs
                WHERE status IN (%s, %s, %s)
                  AND cleanup_required = false
                  AND ended_at IS NOT NULL
                  AND ended_at < %s
                ORDER BY ended_at
                LIMIT %s
                """,
                (SUCCEEDED, FAILED, CANCELLED, before, limit),
            ).fetchall()

    def delete_job(self, job_id: uuid.UUID | str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE id = %s", (job_id,))

    # -- reaper leader election ------------------------------------------

    def try_reaper_lock(self) -> psycopg.Connection | None:
        """Return a dedicated connection holding the reaper lock, or None."""
        conn = psycopg.connect(self.url, autocommit=True)
        try:
            row = conn.execute(
                "SELECT pg_try_advisory_lock(%s)", (0x4E455354,)
            ).fetchone()
            if row and row[0]:
                return conn
        except Exception:
            conn.close()
            raise
        conn.close()
        return None

    def release_reaper_lock(self, conn: psycopg.Connection) -> None:
        with contextlib.suppress(Exception):
            conn.execute("SELECT pg_advisory_unlock(%s)", (0x4E455354,))
        conn.close()

    # -- artifacts ---------------------------------------------------------

    def add_artifact(
        self,
        *,
        job_id: uuid.UUID | str,
        kind: str,
        object_key: str,
        original_name: str,
        size_bytes: int,
        media_type: str,
    ) -> dict[str, Any]:
        if kind not in ("input", "output"):
            raise ValueError("kind must be input or output")
        artifact_id = uuid.uuid4()
        with self.connect() as conn:
            return conn.execute(
                """
                INSERT INTO artifacts (id, job_id, kind, object_key, original_name, size_bytes, media_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
                """,
                (artifact_id, job_id, kind, object_key, original_name, size_bytes, media_type),
            ).fetchone()

    def _insert_artifacts(self, conn: psycopg.Connection, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            conn.execute(
                """
                INSERT INTO artifacts (id, job_id, kind, object_key, original_name, size_bytes, media_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid.uuid4(),
                    row["job_id"],
                    row["kind"],
                    row["object_key"],
                    row["original_name"],
                    row["size_bytes"],
                    row["media_type"],
                ),
            )

    def add_artifacts(self, rows: list[dict[str, Any]]) -> None:
        """Insert artifact metadata in one transaction.

        Callers stage the objects in storage first; a partial failure must not
        leave half a job's outputs visible.
        """
        if not rows:
            return
        with self.connect() as conn:
            self._insert_artifacts(conn, rows)

    def add_output_artifacts(self, rows: list[dict[str, Any]]) -> bool:
        """Insert a job's output metadata exactly once.

        DBOS can replay a step after the metadata transaction committed but
        before the step result was journaled. Object keys are deterministic, so
        the replay only needs to avoid duplicate visible artifact rows.
        """
        if not rows:
            return False
        job_id = rows[0]["job_id"]
        if any(row["job_id"] != job_id or row["kind"] != "output" for row in rows):
            raise ValueError("output metadata must share one job and kind")
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT 1 FROM artifacts WHERE job_id = %s AND kind = 'output' LIMIT 1",
                (job_id,),
            ).fetchone()
            if existing is not None:
                return False
            self._insert_artifacts(conn, rows)
            return True

    def list_artifacts(self, job_id: uuid.UUID | str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM artifacts WHERE job_id = %s ORDER BY kind, created_at", (job_id,)
            ).fetchall()

    def get_artifact(self, job_id: uuid.UUID | str, artifact_id: uuid.UUID | str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM artifacts WHERE job_id = %s AND id = %s", (job_id, artifact_id)
            ).fetchone()

    # -- cleanup -----------------------------------------------------------

    def jobs_needing_cleanup(self) -> list[dict[str, Any]]:
        """Jobs whose microVM may still exist.

        `cleanup_required` is set when a job *starts*, so filtering on that
        flag alone would hand running jobs to the reaper and delete their
        microVM mid-run. Only terminal jobs are safe to clean up.
        """
        with self.connect() as conn:
            return conn.execute(
                """
                SELECT * FROM jobs
                WHERE cleanup_required = true AND status IN (%s, %s, %s)
                ORDER BY created_at
                """,
                (SUCCEEDED, FAILED, CANCELLED),
            ).fetchall()

    def cleanup_done(self, job_id: uuid.UUID | str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE jobs SET cleanup_required = false, cleanup_error = NULL WHERE id = %s", (job_id,)
            )

    def cleanup_failed(self, job_id: uuid.UUID | str, error: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE jobs SET cleanup_required = true, cleanup_error = %s WHERE id = %s", (error, job_id)
            )
