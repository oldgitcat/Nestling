#!/usr/bin/env python3
"""Nestling job runner.

Runs inside a Substrate microVM actor. The Nestling worker reaches it through
atenet-router (or `kubectl ate proxy`) and drives one job over HTTP:

    POST /run              job description and optional traceparent (no file contents)
    PUT  /inputs/<name>    one input file, raw body
    POST /start            start the agent process
    GET  /status           state, final answer, output file list, terminal telemetry
    GET  /outputs/<name>   one output file, raw body
    GET  /logs             new goose transcript bytes from ?offset= (name=goose|err)
    POST /cancel           stop the agent process

The agent itself (agent.py) is a separate process, so cancellation and
timeouts can actually terminate it, and a non-zero exit is reported as a
failure rather than hidden behind a successful runner exit.

Only the standard library is used: no dependencies inside the sandbox.
"""

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __name__ == "__main__" and not __package__:  # Image entrypoint: python3 runner.py.
    from agent import (
        configured_extension_names,
        sanitize_telemetry,
        validated_traceparent,
    )
else:
    from runner.agent import (
        configured_extension_names,
        sanitize_telemetry,
        validated_traceparent,
    )

WORKSPACE = os.environ.get("NESTLING_WORKSPACE", "/workspace")
INPUT_DIR = os.path.join(WORKSPACE, "input")
OUTPUT_DIR = os.path.join(WORKSPACE, "output")
TMP_DIR = os.path.join(WORKSPACE, "tmp")

PORT = int(os.environ.get("NESTLING_PORT", "8080"))
AGENT = os.environ.get("NESTLING_AGENT", "/opt/nestling/agent.py")

MAX_INPUT_FILES = int(os.environ.get("NESTLING_MAX_INPUT_FILES", "10"))
MAX_INPUT_FILE_BYTES = int(os.environ.get("NESTLING_MAX_INPUT_FILE_BYTES", str(20 * 1024 * 1024)))
MAX_OUTPUT_FILES = int(os.environ.get("NESTLING_MAX_OUTPUT_FILES", "20"))
MAX_OUTPUT_FILE_BYTES = int(os.environ.get("NESTLING_MAX_OUTPUT_FILE_BYTES", str(20 * 1024 * 1024)))
MAX_BODY_BYTES = int(os.environ.get("NESTLING_MAX_BODY_BYTES", str(64 * 1024 * 1024)))

def safe_name(name: str) -> str:
    """Reject anything that could escape the workspace or name a device.

    Names are whatever the agent wrote into the output directory, so spaces and
    leading dots are fine; path separators, NUL and dot names are not.
    """
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 255
        or name in (".", "..")
        or "/" in name
        or "\x00" in name
    ):
        raise ValueError("unsafe file name")
    return name


def reset_workspace() -> None:
    for d in (INPUT_DIR, OUTPUT_DIR, TMP_DIR):
        shutil.rmtree(d, ignore_errors=True)
    for d in (INPUT_DIR, OUTPUT_DIR, TMP_DIR):
        os.makedirs(d, mode=0o755, exist_ok=True)


RESERVED_WORKSPACE_ENTRIES = {
    os.path.basename(INPUT_DIR),
    os.path.basename(OUTPUT_DIR),
    os.path.basename(TMP_DIR),
    # FakeSubstrate writes its diagnostics here to survive reset_workspace().
    "runner.log",
}


def output_candidates():
    """Deliverables: the output directory plus stray files in the workspace root.

    Agents routinely save to their working directory instead of the output
    directory. Those files are results too, so they are collected as well.
    """
    for entry in sorted(os.listdir(OUTPUT_DIR)):
        yield entry, os.path.join(OUTPUT_DIR, entry)
    for entry in sorted(os.listdir(WORKSPACE)):
        if entry in RESERVED_WORKSPACE_ENTRIES:
            continue
        yield entry, os.path.join(WORKSPACE, entry)


def output_path(name: str) -> str | None:
    """Resolve a listed output name to the same path used for collection."""
    name = safe_name(name)
    for base in (OUTPUT_DIR, WORKSPACE):
        if base == WORKSPACE and name in RESERVED_WORKSPACE_ENTRIES:
            continue
        path = os.path.join(base, name)
        if not os.path.islink(path) and os.path.isfile(path):
            return path
    return None


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


MAX_LOG_CHUNK = 4 * 1024 * 1024
LOG_FILES = {"goose": "goose.jsonl", "err": "goose.err"}


def read_log(name: str, offset: int) -> tuple[bytes, int]:
    """Return complete transcript lines from offset and the next byte offset."""
    filename = LOG_FILES.get(name)
    if filename is None:
        raise ValueError("unknown log")
    path = os.path.join(TMP_DIR, filename)
    try:
        size = os.path.getsize(path)
    except OSError:
        return b"", 0
    if offset < 0 or offset > size:
        offset = 0
    with open(path, "rb") as stream:
        stream.seek(offset)
        data = stream.read(MAX_LOG_CHUNK)
    end = data.rfind(b"\n") + 1
    if end:
        return data[:end], offset + end
    # A complete file without a trailing newline is still deliverable. For a
    # single oversized line, advance instead of blocking the reader forever;
    # the app treats the fragments as raw log text.
    if data and (offset + len(data) == size or len(data) == MAX_LOG_CHUNK):
        return data, offset + len(data)
    return b"", offset


def parse_json_object(raw: bytes) -> dict:
    try:
        body = json.loads(raw or b"{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(body, dict):
        raise ValueError("request body must be a JSON object")
    return body


def _positive_int(value, default: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if parsed < 1:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


class Runner:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state = "idle"  # idle|prepared|running|succeeded|failed|cancelled
        self.job = {}
        self.inputs = []  # [{"name":..., "size":...}]
        self.outputs = []
        self.answer = ""
        self.error = ""
        self.telemetry = None
        self.exit_code = None
        self.started_at = None
        self.ended_at = None
        self.proc = None
        self.deadline = None
        self.cancel_requested = False
        self.thread = None

    # -- job setup ---------------------------------------------------------

    def prepare(self, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ValueError("request body must be a JSON object")
        instruction = body.get("instruction")
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("instruction must be a non-empty string")
        model = body.get("model") or {}
        if not isinstance(model, dict) or not model.get("base_url") or not model.get("model"):
            raise ValueError("model.base_url and model.model are required")
        traceparent = validated_traceparent(body.get("traceparent"))
        timeout_seconds = _positive_int(body.get("timeout_seconds"), 900, "timeout_seconds")
        if timeout_seconds > 24 * 3600:
            raise ValueError("timeout_seconds out of range")
        max_output_files = _positive_int(
            body.get("max_output_files"), MAX_OUTPUT_FILES, "max_output_files"
        )
        max_output_file_bytes = _positive_int(
            body.get("max_output_file_bytes"), MAX_OUTPUT_FILE_BYTES, "max_output_file_bytes"
        )

        with self.lock:
            if self.state == "running":
                raise ValueError("a job is already running")
            reset_workspace()
            self.job = {
                "instruction": instruction,
                "model": {
                    "base_url": str(model["base_url"]),
                    "model": str(model["model"]),
                },
                "timeout_seconds": timeout_seconds,
                "max_output_files": max_output_files,
                "max_output_file_bytes": max_output_file_bytes,
            }
            if traceparent is not None:
                self.job["traceparent"] = traceparent
            self.inputs, self.outputs = [], []
            self.answer, self.error = "", ""
            self.telemetry = None
            self.exit_code = None
            self.started_at = self.ended_at = None
            self.cancel_requested = False
            self.state = "prepared"
            return {"state": self.state}

    def add_input(self, name: str, data: bytes) -> dict:
        name = safe_name(name)
        if len(data) > MAX_INPUT_FILE_BYTES:
            raise ValueError("input file too large")
        with self.lock:
            if self.state != "prepared":
                raise ValueError("inputs are only accepted before /start")
            if len(self.inputs) >= MAX_INPUT_FILES:
                raise ValueError("too many input files")
            if any(i["name"] == name for i in self.inputs):
                raise ValueError("duplicate input file")
            path = os.path.join(INPUT_DIR, name)
            with open(path, "wb") as f:
                f.write(data)
            self.inputs.append({"name": name, "size": len(data)})
            return {"name": name, "size": len(data)}

    # -- execution ---------------------------------------------------------

    def _agent_env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": TMP_DIR,
            "NESTLING_WORKSPACE": WORKSPACE,
            "PYTHONUNBUFFERED": "1",
        }
        for key in (
            "NESTLING_GOOSE_BIN",
            "NESTLING_GOOSE_MAX_TURNS",
            "NESTLING_GOOSE_DEBUG",
            "NESTLING_GOOSE_EXTENSIONS",
            "NESTLING_GOOSE_SKILLS_DIR",
            "NESTLING_TRUST_BUNDLE",
            "GHIDRA_INSTALL_DIR",
            "JAVA_HOME",
            "REA_KUNA_COMMAND",
            "REA_JADX_MCP_JAR",
        ):
            if key in os.environ:
                env[key] = os.environ[key]
        for key, value in os.environ.items():
            if key.startswith("FAKE_GOOSE_"):
                env[key] = value
        return env

    def start(self) -> dict:
        # Hold the lock from the prepared check until proc and monitor exist.
        # Otherwise /cancel can observe "running" while proc is still None.
        with self.lock:
            if self.state != "prepared":
                raise ValueError("no prepared job")
            job = dict(self.job)
            job["inputs"] = list(self.inputs)
            job_path = os.path.join(TMP_DIR, "job.json")
            result_path = os.path.join(TMP_DIR, "result.json")
            log = None
            proc = None
            try:
                with open(job_path, "w", encoding="utf-8") as f:
                    json.dump(job, f)
                log = open(os.path.join(TMP_DIR, "agent.log"), "ab")
                proc = subprocess.Popen(
                    [sys.executable, AGENT, job_path, result_path],
                    cwd=WORKSPACE,
                    env=self._agent_env(),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                self.proc = proc
                self.started_at = time.time()
                self.deadline = time.monotonic() + job["timeout_seconds"]
                self.state = "running"
                self.thread = threading.Thread(target=self._monitor, daemon=True)
                self.thread.start()
            except Exception as exc:
                if proc is not None and proc.poll() is None:
                    self._kill()
                self.state = "failed"
                self.error = f"could not start agent: {type(exc).__name__}: {exc}"[:2000]
                self.ended_at = time.time()
                self.exit_code = proc.returncode if proc is not None else None
                raise ValueError(self.error) from exc
            finally:
                if log is not None:
                    log.close()
            return {"state": self.state}

    def _monitor(self) -> None:
        timed_out = False
        while True:
            rc = self.proc.poll()
            if rc is not None:
                break
            if self.cancel_requested:
                self._kill()
                rc = self.proc.wait()
                break
            if time.monotonic() > self.deadline:
                timed_out = True
                self._kill()
                rc = self.proc.wait()
                break
            time.sleep(0.2)

        with self.lock:
            self.exit_code = rc
            self.ended_at = time.time()
            if self.cancel_requested:
                self.state = "cancelled"
                self.error = "cancelled"
            elif timed_out:
                self.state = "failed"
                self.error = "timeout"
            elif rc != 0:
                self.state = "failed"
                self.error = self._agent_error() or f"agent exited with code {rc}"
            else:
                try:
                    problem = self._collect_outputs()
                except Exception as exc:
                    # Never leave the job stuck in "running".
                    self.state = "failed"
                    self.error = f"collecting outputs failed: {type(exc).__name__}: {exc}"[:2000]
                else:
                    if problem:
                        self.state = "failed"
                        self.error = problem

    def _kill(self) -> None:
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def _read_agent_result(self) -> dict:
        with open(os.path.join(TMP_DIR, "result.json"), encoding="utf-8") as f:
            result = json.load(f)
        if not isinstance(result, dict):
            raise ValueError("expected a result object")
        self.telemetry = sanitize_telemetry(result.get("telemetry"))
        return result

    def _agent_error(self) -> str:
        try:
            result = self._read_agent_result()
            return str(result.get("error") or "")[:2000]
        except (OSError, ValueError, RecursionError):
            pass
        try:
            with open(os.path.join(TMP_DIR, "agent.log"), encoding="utf-8", errors="replace") as f:
                return f.read()[-2000:].strip()
        except OSError:
            return ""

    def _collect_outputs(self) -> str:
        try:
            result = self._read_agent_result()
        except (OSError, ValueError, RecursionError) as exc:
            return f"agent produced no readable result: {exc}"
        self.answer = str(result.get("answer") or "")

        outputs = []
        count = 0
        seen = set()
        max_files = self.job.get("max_output_files", MAX_OUTPUT_FILES)
        max_file_bytes = self.job.get("max_output_file_bytes", MAX_OUTPUT_FILE_BYTES)
        for entry, path in output_candidates():
            if entry in seen:
                continue
            seen.add(entry)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            count += 1
            if count > max_files:
                return "too many output files"
            size = os.path.getsize(path)
            if size > max_file_bytes:
                return f"output file too large: {entry}"
            outputs.append({"name": entry, "size": size, "sha256": sha256_file(path)})
        self.outputs = outputs
        self.state = "succeeded"
        return ""

    def cancel(self) -> dict:
        with self.lock:
            if self.state == "prepared":
                self.state = "cancelled"
                self.error = "cancelled"
                self.ended_at = time.time()
            elif self.state == "running":
                # start() publishes running only after self.proc is set; do not
                # require the process object again here.
                self.cancel_requested = True
        return {"state": self.state}

    def status(self) -> dict:
        with self.lock:
            status = {
                "state": self.state,
                "answer": self.answer,
                "error": self.error,
                "exit_code": self.exit_code,
                "inputs": self.inputs,
                "outputs": self.outputs,
                "started_at": self.started_at,
                "ended_at": self.ended_at,
                "timeout_seconds": self.job.get("timeout_seconds"),
                # Launch configuration for the control plane, not skill activity.
                "extensions_configured": configured_extension_names(),
            }
            if self.state in ("succeeded", "failed", "cancelled"):
                status["telemetry"] = self.telemetry or sanitize_telemetry(None)
            return status


RUNNER = Runner()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "nestling-runner"

    def log_message(self, fmt, *args):  # keep logs free of bodies and secrets
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # -- helpers -----------------------------------------------------------

    def _send(self, code: int, payload: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"))

    def _error(self, code: int, message: str) -> None:
        self._json(code, {"error": message})

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("request body too large")
        return self.rfile.read(length)

    def _route(self) -> str:
        return self.path.split("?", 1)[0]

    # -- methods -----------------------------------------------------------

    def do_GET(self) -> None:
        route = self._route()
        if route in ("/healthz", "/readyz"):
            self._send(200, b"ok", "text/plain")
            return
        if route == "/status":
            self._json(200, RUNNER.status())
            return
        if route.startswith("/outputs/"):
            name = urllib.parse.unquote(route[len("/outputs/"):])
            try:
                path = output_path(name)
            except ValueError:
                self._error(400, "unsafe file name")
                return
            if path is None:
                self._error(404, "not found")
                return
            with open(path, "rb") as f:
                self._send(200, f.read(), "application/octet-stream")
            return
        if route == "/logs":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            name = query.get("name", ["goose"])[0]
            try:
                offset = int(query.get("offset", ["0"])[0] or 0)
                data, next_offset = read_log(name, offset)
            except ValueError as exc:
                self._error(400, str(exc))
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Log-Offset", str(next_offset))
            self.end_headers()
            self.wfile.write(data)
            return
        self._error(404, "not found")

    def do_PUT(self) -> None:
        if not self._route().startswith("/inputs/"):
            self._error(404, "not found")
            return
        name = urllib.parse.unquote(self._route()[len("/inputs/"):])
        try:
            body = self._read_body()
            info = RUNNER.add_input(name, body)
        except ValueError as exc:
            self._error(400, str(exc))
            return
        self._json(201, info)

    def do_POST(self) -> None:
        route = self._route()
        if route == "/run":
            try:
                self._json(200, RUNNER.prepare(parse_json_object(self._read_body())))
            except (ValueError, TypeError) as exc:
                self._error(400, str(exc))
            return
        if route == "/start":
            try:
                self._json(202, RUNNER.start())
            except ValueError as exc:
                self._error(409, str(exc))
            return
        if route == "/cancel":
            self._json(200, RUNNER.cancel())
            return
        self._error(404, "not found")


def main() -> None:
    reset_workspace()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    sys.stderr.write(f"nestling-runner listening on :{PORT}\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
