"""Runner HTTP client tests using httpx.MockTransport."""

import json

import httpx

from nestling.runner_client import RunnerClient


def _client(handler):
    client = RunnerClient("http://runner.test")
    client._client.close()
    client._client = httpx.Client(base_url="http://runner.test", transport=httpx.MockTransport(handler))
    return client


def test_output_names_are_encoded_as_one_path_segment():
    paths = []

    def handler(request):
        paths.append(request.url.raw_path)
        return httpx.Response(200, content=b"ok", request=request)

    client = _client(handler)
    try:
        assert client.output("a#b.txt") == b"ok"
        assert client.output("a?b.txt") == b"ok"
        assert client.output("a%2Etxt") == b"ok"
        assert client.output("with space.txt") == b"ok"
    finally:
        client.close()

    assert paths == [
        b"/outputs/a%23b.txt",
        b"/outputs/a%3Fb.txt",
        b"/outputs/a%252Etxt",
        b"/outputs/with%20space.txt",
    ]


def test_prepare_sends_publish_limits_to_the_runner():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"state": "prepared"}, request=request)

    client = _client(handler)
    try:
        client.prepare(
            instruction="test",
            model_base_url="http://model/v1",
            model_id="model",
            timeout_seconds=30,
            max_output_files=3,
            max_output_file_bytes=4096,
        )
    finally:
        client.close()

    assert bodies[0]["max_output_files"] == 3
    assert bodies[0]["max_output_file_bytes"] == 4096
