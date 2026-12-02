"""HTTP client for the Nestling runner inside a Substrate actor.

The runner protocol is Nestling's own convention, not a claimed Substrate API:
  POST /run, PUT /inputs/<name>, POST /start, GET /status,
  GET /outputs/<name>, POST /cancel
"""

from urllib.parse import quote

import httpx


class RunnerError(RuntimeError):
    pass


class RunnerClient:
    def __init__(self, base_url: str, timeout: float = 60.0) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "RunnerClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def prepare(
        self, *, instruction: str, model_base_url: str, model_id: str,
        timeout_seconds: int, traceparent: str | None = None,
        max_output_files: int | None = None,
        max_output_file_bytes: int | None = None,
    ) -> dict:
        body: dict = {
            "instruction": instruction,
            "model": {"base_url": model_base_url, "model": model_id},
            "timeout_seconds": timeout_seconds,
        }
        if max_output_files is not None:
            body["max_output_files"] = max_output_files
        if max_output_file_bytes is not None:
            body["max_output_file_bytes"] = max_output_file_bytes
        if traceparent is not None:
            body["traceparent"] = traceparent
        response = self._client.post("/run", json=body)
        return _json(response)

    def upload_input(self, name: str, data: bytes) -> dict:
        response = self._client.put(
            f"/inputs/{name}", content=data, headers={"Content-Type": "application/octet-stream"}
        )
        return _json(response)

    def start(self) -> dict:
        return _json(self._client.post("/start"))

    def status(self) -> dict:
        return _json(self._client.get("/status"))

    def output(self, name: str) -> bytes:
        response = self._client.get(f"/outputs/{quote(name, safe='')}")
        if response.status_code != 200:
            raise RunnerError(f"output {name!r}: HTTP {response.status_code}")
        return response.content

    def iter_output(self, name: str, chunk_size: int = 64 * 1024):
        path = f"/outputs/{quote(name, safe='')}"
        with self._client.stream("GET", path) as response:
            if response.status_code != 200:
                raise RunnerError(f"output {name!r}: HTTP {response.status_code}")
            yield from response.iter_bytes(chunk_size)

    def logs(self, name: str, offset: int = 0) -> tuple[bytes, int]:
        """Return a chunk of one runner log stream and the next byte offset."""
        response = self._client.get("/logs", params={"name": name, "offset": offset})
        if response.status_code == 404:
            # Older runner images have no log endpoint; treat it as empty.
            return b"", offset
        if response.status_code != 200:
            raise RunnerError(f"log {name!r}: HTTP {response.status_code}")
        try:
            next_offset = int(response.headers.get("X-Log-Offset", offset))
        except ValueError:
            next_offset = offset
        return response.content, next_offset

    def cancel(self) -> dict:
        return _json(self._client.post("/cancel"))


def _json(response: httpx.Response) -> dict:
    if response.status_code >= 400:
        try:
            message = response.json().get("error", response.text)
        except ValueError:
            message = response.text
        raise RunnerError(f"runner returned HTTP {response.status_code}: {message}")
    try:
        return response.json()
    except ValueError as exc:
        raise RunnerError(f"runner returned invalid JSON: {exc}") from exc
