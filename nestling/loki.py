"""Best-effort Loki ingestion for goose transcripts.

Only the application talks to Loki. The runner writes the transcript inside the
microVM; the workflow pulls new bytes through the existing runner tunnel and
forwards them here. The sandbox never gets a Loki route or credentials.
"""

from __future__ import annotations

import json
import logging
import time

import httpx

log = logging.getLogger(__name__)

MAX_LINE_BYTES = 900_000
MAX_LINES_PER_REQUEST = 2_000
RETRY_AFTER_SECONDS = 5.0

_MESSAGE_ROLES = {"assistant", "user", "tool", "system"}


def _labels_for_line(line: bytes) -> tuple[str, str]:
    """Return (event, role) for one JSONL line; unknown lines stay raw."""
    try:
        event = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "raw", ""
    if not isinstance(event, dict):
        return "raw", ""
    kind = event.get("type")
    if kind == "message":
        message = event.get("message")
        role = message.get("role") if isinstance(message, dict) else None
        return "message", role if isinstance(role, str) and role in _MESSAGE_ROLES else ""
    if kind == "complete":
        return "usage", ""
    if kind == "error":
        return "error", ""
    return "raw", ""


class LokiPusher:
    """Push job logs in small batches. Failures never affect the job."""

    def __init__(self, base_url: str, timeout: float = 2.0) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.enabled = bool(self.base_url)
        self._client = httpx.Client(timeout=timeout) if self.enabled else None
        self._push_url = f"{self.base_url}/loki/api/v1/push"
        self._retry_at = 0.0

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def query_job(self, job_id: str, limit: int = 500) -> list[dict]:
        """Return the latest transcript entries for a job, oldest first."""
        if not self.enabled or self._client is None:
            return []
        now = time.time_ns()
        params = {
            "query": f'{{job_id="{job_id}"}}',
            "start": str(now - 7 * 24 * 3600 * 10**9),
            "end": str(now),
            "limit": str(max(1, min(limit, 1000))),
            "direction": "backward",
        }
        try:
            response = self._client.get(f"{self.base_url}/loki/api/v1/query_range", params=params)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            log.warning("Loki query failed (%s)", type(exc).__name__)
            return []

        rows = []
        for stream in payload.get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            for timestamp, line in stream.get("values", []):
                try:
                    ts = int(timestamp)
                except (TypeError, ValueError):
                    continue
                rows.append({
                    "ts": ts,
                    "stream": labels.get("stream", ""),
                    "event": labels.get("event", ""),
                    "role": labels.get("role", ""),
                    "line": line,
                })
        rows.sort(key=lambda row: row["ts"])
        return rows[-limit:]

    def push(self, *, job_id: str, stream: str, data: bytes) -> bool:
        """Return True only if every line was accepted by Loki."""
        if not self.enabled or not data:
            return True
        if time.monotonic() < self._retry_at:
            return False

        lines = data.splitlines()
        if not lines:
            return True
        now = time.time_ns()
        for start in range(0, len(lines), MAX_LINES_PER_REQUEST):
            batch = lines[start : start + MAX_LINES_PER_REQUEST]
            streams: dict[tuple[str, str], list[list[str]]] = {}
            for index, raw in enumerate(batch):
                if len(raw) > MAX_LINE_BYTES:
                    raw = raw[:MAX_LINE_BYTES] + b"...[truncated]"
                event, role = _labels_for_line(raw)
                streams.setdefault((event, role), []).append(
                    [str(now + start + index), raw.decode("utf-8", "replace")]
                )
            payload = {"streams": []}
            for (event, role), values in streams.items():
                labels = {
                    "app": "nestling",
                    "job_id": job_id,
                    "stream": stream,
                    "event": event,
                }
                if role:
                    labels["role"] = role
                payload["streams"].append({"stream": labels, "values": values})
            try:
                response = self._client.post(self._push_url, json=payload)
            except httpx.HTTPError as exc:
                log.warning("Loki push failed (%s)", type(exc).__name__)
                self._retry_at = time.monotonic() + RETRY_AFTER_SECONDS
                return False
            if response.status_code >= 300:
                log.warning("Loki push returned HTTP %s", response.status_code)
                self._retry_at = time.monotonic() + RETRY_AFTER_SECONDS
                return False
        self._retry_at = 0.0
        return True
