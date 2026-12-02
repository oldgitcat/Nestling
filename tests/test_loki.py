"""Loki payload tests: labels and batching, no network."""

import json

from nestling.loki import LokiPusher, _labels_for_line


class _Response:
    def __init__(self, status_code=204):
        self.status_code = status_code


class _Client:
    def __init__(self, status_code=204):
        self.status_code = status_code
        self.calls = []
        self.closed = False

    def post(self, url, json):
        self.calls.append((url, json))
        return _Response(self.status_code)

    def close(self):
        self.closed = True


class _QueryResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _QueryClient:
    def __init__(self, payload):
        self.payload = payload
        self.get_calls = []

    def get(self, url, params):
        self.get_calls.append((url, params))
        return _QueryResponse(self.payload)

    def close(self):
        return None


def test_labels_for_stream_events():
    message = json.dumps(
        {"type": "message", "message": {"role": "assistant", "content": []}}
    ).encode()
    assert _labels_for_line(message) == ("message", "assistant")
    assert _labels_for_line(b'{"type":"complete","total_tokens":3}') == ("usage", "")
    assert _labels_for_line(b'{"type":"error","message":"boom"}') == ("error", "")
    assert _labels_for_line(b"not json") == ("raw", "")
    assert _labels_for_line(b'{"type":"message","message":{"role":"other"}}') == ("message", "")
    assert _labels_for_line(b'{"type":"message","message":{"role":[]}}') == ("message", "")
    assert _labels_for_line(b'{"type":"message","message":{"role":{}}}') == ("message", "")


def test_push_groups_lines_by_event_and_role():
    pusher = LokiPusher("http://loki.telemetry.svc.cluster.local:3100")
    client = _Client()
    pusher._client = client
    data = (
        b'{"type":"message","message":{"role":"assistant","content":[]}}\n'
        b'{"type":"message","message":{"role":"user","content":[]}}\n'
        b'{"type":"complete","total_tokens":3}\n'
    )
    assert pusher.push(job_id="job-1", stream="goose", data=data) is True
    assert len(client.calls) == 1
    url, payload = client.calls[0]
    assert url == "http://loki.telemetry.svc.cluster.local:3100/loki/api/v1/push"
    streams = {(s["stream"]["event"], s["stream"].get("role")): s for s in payload["streams"]}
    assert set(streams) == {("message", "assistant"), ("message", "user"), ("usage", None)}
    assert all(s["stream"]["app"] == "nestling" for s in payload["streams"])
    assert all(s["stream"]["job_id"] == "job-1" for s in payload["streams"])
    assert all(s["stream"]["stream"] == "goose" for s in payload["streams"])


def test_query_job_returns_latest_lines_oldest_first():
    payload = {"data": {"result": [
        {"stream": {"stream": "goose", "event": "message", "role": "assistant"},
         "values": [["300", "three"], ["100", "one"]]},
        {"stream": {"stream": "err", "event": "raw"},
         "values": [["200", "two"]]},
    ]}}
    pusher = LokiPusher("http://loki:3100")
    client = _QueryClient(payload)
    pusher._client = client

    rows = pusher.query_job("job-1", limit=10)

    assert [row["line"] for row in rows] == ["one", "two", "three"]
    assert rows[0]["stream"] == "goose"
    url, params = client.get_calls[0]
    assert url.endswith("/loki/api/v1/query_range")
    assert params["query"] == '{job_id="job-1"}'
    assert params["direction"] == "backward"


def test_disabled_pusher_is_a_noop():
    pusher = LokiPusher("")
    assert pusher.enabled is False
    assert pusher.push(job_id="job-1", stream="goose", data=b"line\n") is True
    assert pusher.query_job("job-1") == []


def test_failed_push_keeps_the_offset_for_retry():
    pusher = LokiPusher("http://loki:3100")
    pusher._client = _Client(status_code=500)
    assert pusher.push(job_id="job-1", stream="goose", data=b"line\n") is False
    # The circuit breaker skips immediate retries, but the caller stays at the
    # old offset and will retry after the backoff.
    client = _Client()
    pusher._client = client
    pusher._retry_at = 0.0
    assert pusher.push(job_id="job-1", stream="goose", data=b"line\n") is True
