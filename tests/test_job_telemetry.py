import json

from nestling import telemetry


JOB = "b972cd3c-4a5a-47ef-ad44-90a352c4f260"
START = 1_795_200_000 * telemetry.NS
END = START + 10 * telemetry.NS


def attrs(record):
    return {a["key"]: next(iter(a["value"].values())) for a in record["attributes"]}


def test_job_traceparent_is_opt_in_and_matches_export(monkeypatch):
    monkeypatch.delenv("NESTLING_OTLP_TRACES_URL", raising=False)
    assert telemetry.traceparent(JOB) is None
    monkeypatch.setenv("NESTLING_OTLP_TRACES_URL", "http://collector:4318/v1/traces")
    trace_id, span_id = telemetry.trace_ids(JOB)
    assert telemetry.traceparent(JOB) == f"00-{trace_id}-{span_id}-01"
    root = telemetry.job_payload(JOB, START, END, "succeeded")["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert (root["traceId"], root["spanId"]) == (trace_id, span_id)
    assert "gen_ai.usage.total_tokens" not in attrs(root)


def test_job_trace_contains_only_bounded_tool_metadata():
    report = {
        "usage": {"input_tokens": 7, "output_tokens": None, "total_tokens": True},
        "skills_configured": [{"name": "review", "version": "1.2.3", "body": "do-not-export"}],
        "tools": [
            {"name": "load_skill", "status": "ok", "skill": "review", "skill_version": "forged", "started_at": START // telemetry.NS + 1,
             "ended_at": START // telemetry.NS + 2, "arguments": {"text": "do-not-export"}},
            {"name": "load_skill", "status": "unknown", "skill": "other"},
            {"name": "developer__shell", "status": "error", "error": "do-not-export"},
            {"name": "a tool with spaces", "status": "ok"},
        ],
    }
    payload = telemetry.job_payload(JOB, START, END, "failed", report, model="google/gemini-2.5-flash-lite")
    root, loaded, unknown, failed = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert attrs(root)["gen_ai.usage.input_tokens"] == "7"
    assert "gen_ai.usage.total_tokens" not in attrs(root)
    assert attrs(root["events"][0])["goose.skill.state"] == "configured"
    assert attrs(loaded)["goose.skill.state"] == "loaded"
    assert attrs(loaded)["goose.skill.version"] == "1.2.3"
    assert attrs(unknown)["goose.skill.state"] == "load_requested"
    assert failed["status"]["code"] == 2
    assert root["status"]["code"] == 2
    assert all(s["parentSpanId"] == root["spanId"] for s in (loaded, unknown, failed))
    assert int(loaded["endTimeUnixNano"]) - int(loaded["startTimeUnixNano"]) == telemetry.NS
    assert "do-not-export" not in json.dumps(payload)


def test_export_failure_does_not_raise(monkeypatch, caplog):
    monkeypatch.setenv("NESTLING_OTLP_TRACES_URL", "http://collector:4318/v1/traces")

    def broken(*args, **kwargs):
        raise OSError("do-not-export")

    monkeypatch.setattr(telemetry, "urlopen", broken)
    telemetry.export_job(JOB, START, "succeeded")
    assert "trace export failed" in caplog.text
    assert "do-not-export" not in caplog.text
