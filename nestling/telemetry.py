"""Best-effort job traces sent from the app, not from the sandbox."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)
IDENTIFIER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", re.ASCII)
NS = 1_000_000_000


def trace_ids(job_id: str) -> tuple[str, str]:
    # Stable across DBOS replay so an already-running actor keeps its parent.
    digest = hashlib.sha256(f"nestling.job.v1:{job_id}".encode()).hexdigest()
    return digest[:32], digest[32:48]


def traceparent(job_id: str) -> str | None:
    if not os.environ.get("NESTLING_OTLP_TRACES_URL"):
        return None
    trace_id, span_id = trace_ids(job_id)
    return f"00-{trace_id}-{span_id}-01"


def _attributes(values: dict[str, str | int]) -> list[dict]:
    return [
        {"key": key, "value": {"intValue": str(value)} if type(value) is int else {"stringValue": value}}
        for key, value in values.items()
    ]


def _identifier(value) -> str | None:
    return value if isinstance(value, str) and IDENTIFIER.fullmatch(value) else None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value, limit: int) -> list:
    return value[:limit] if isinstance(value, list) else []


def _message_time(value, start: int, end: int, fallback: int) -> int:
    if type(value) is not int or not 0 < value < 10**11:
        return fallback
    return min(end, max(start, value * NS))


TRACE_DASHBOARD = "nestling-trace"


def grafana_trace_url(base_url: str, trace_id: str) -> str:
    """Open one Tempo trace in the dedicated Grafana trace dashboard."""
    query = urlencode({"var-trace_id": trace_id, "from": "now-14d", "to": "now"})
    return f"{base_url.rstrip('/')}/d/{TRACE_DASHBOARD}?{query}&kiosk"


def job_payload(job_id: str, start: int, end: int, state: str, report=None, *, model: str = "") -> dict:
    """Whitelist trace fields at the boundary even if the runner is untrusted."""
    trace_id, parent = trace_ids(job_id)
    report = _dict(report)
    state = state if state in {"succeeded", "failed", "cancelled"} else "unknown"
    attributes: dict[str, str | int] = {
        "nestling.job.id": job_id,
        "nestling.job.status": state,
        "goose.extension.configured": "developer",
    }
    if _identifier(model.replace("/", "_")):
        attributes["gen_ai.request.model"] = model
    usage = _dict(report.get("usage"))
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        count = usage.get(key)
        if type(count) is int and 0 <= count < 2**53:
            attributes[f"gen_ai.usage.{key}"] = count

    root = {
        "traceId": trace_id, "spanId": parent, "name": "nestling.job", "kind": 1,
        "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
        "attributes": _attributes(attributes),
        "status": {"code": 2 if state == "failed" else 1 if state == "succeeded" else 0},
        "events": [],
    }
    versions: dict[str, str | None] = {}
    for item in _list(report.get("skills_configured"), 32):
        item = _dict(item)
        name = _identifier(item.get("name"))
        if name is None or name in versions:
            continue
        version = _identifier(item.get("version"))
        versions[name] = version
        attrs = {"goose.skill.name": name, "goose.skill.state": "configured"}
        if version is not None:
            attrs["goose.skill.version"] = version
        root["events"].append({"name": "goose.skill.configured", "timeUnixNano": str(start),
                               "attributes": _attributes(attrs)})

    spans = [root]
    for index, item in enumerate(_list(report.get("tools"), 64)):
        item = _dict(item)
        tool = _identifier(item.get("name"))
        if tool is None:
            continue
        outcome = item.get("status")
        if outcome not in ("ok", "error", "unknown"):
            outcome = "unknown"
        attrs = {"gen_ai.tool.name": tool, "goose.tool.outcome": outcome}
        skill = _identifier(item.get("skill")) if tool == "load_skill" else None
        if skill:
            attrs["goose.skill.name"] = skill
            attrs["goose.skill.state"] = {"ok": "loaded", "error": "load_failed", "unknown": "load_requested"}[outcome]
            version = versions.get(skill)
            if version is not None:
                attrs["goose.skill.version"] = version
        span_start = _message_time(item.get("started_at"), start, end, end)
        span_end = _message_time(item.get("ended_at"), span_start, end, span_start)
        # Goose has message timestamps at second precision, no tool execution timer.
        attrs["goose.tool.timing"] = "message_timestamps" if type(item.get("started_at")) is int and type(item.get("ended_at")) is int else "not_reported"
        span_id = hashlib.sha256(f"{trace_id}:tool:{index}".encode()).hexdigest()[:16]
        spans.append({
            "traceId": trace_id, "parentSpanId": parent,
            "spanId": span_id,
            "name": "goose.skill.load" if skill else "goose.tool", "kind": 1,
            "startTimeUnixNano": str(span_start), "endTimeUnixNano": str(span_end),
            "attributes": _attributes(attrs),
            "status": {"code": 2 if outcome == "error" else 1 if outcome == "ok" else 0},
        })
        if tool == "delegate" and (subagent := _identifier(item.get("subagent_session_id"))):
            sub_start = _message_time(item.get("subagent_started_at"), start, end, span_start)
            sub_end = _message_time(item.get("subagent_ended_at"), start, end, end)
            completed = item.get("subagent_ended_at") is not None
            sub_outcome = "error" if outcome == "error" else "completed" if completed else "unknown"
            sub_attrs = {
                "goose.subagent.session_id": subagent,
                "goose.subagent.outcome": sub_outcome,
            }
            if isinstance(item.get("subagent_foreground"), bool):
                sub_attrs["goose.subagent.foreground"] = "true" if item["subagent_foreground"] else "false"
            spans.append({
                "traceId": trace_id, "parentSpanId": span_id,
                "spanId": hashlib.sha256(f"{trace_id}:subagent:{subagent}".encode()).hexdigest()[:16],
                "name": "goose.subagent", "kind": 1,
                "startTimeUnixNano": str(sub_start), "endTimeUnixNano": str(max(sub_start, sub_end)),
                "attributes": _attributes(sub_attrs),
                "status": {"code": 2 if sub_outcome == "error" else 1 if sub_outcome == "completed" else 0},
            })
    return {"resourceSpans": [{
        "resource": {"attributes": _attributes({"service.name": "nestling"})},
        "scopeSpans": [{"scope": {"name": "nestling.workflow"}, "spans": spans}],
    }]}


def export_job(job_id: str, start: int, state: str, report=None, *, model: str = "") -> None:
    endpoint = os.environ.get("NESTLING_OTLP_TRACES_URL")
    if not endpoint:
        return
    try:
        payload = job_payload(job_id, start, time.time_ns(), state, report, model=model)
        request = Request(endpoint, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=2) as response:
            result = json.loads(response.read(4096) or b"{}")
            if int(result.get("partialSuccess", {}).get("rejectedSpans", 0)):
                log.warning("Collector rejected some Nestling spans")
    except Exception as exc:  # Telemetry must not affect the job or its cleanup.
        log.warning("Nestling trace export failed (%s)", type(exc).__name__)
