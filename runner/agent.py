#!/usr/bin/env python3
"""Nestling agent: runs goose non-interactively inside the sandbox.

goose is started as a child process with the OpenAI-compatible endpoint
configured through its documented environment variables:

    GOOSE_PROVIDER=openai
    GOOSE_MODEL=<model>
    OPENAI_HOST=<scheme://host[:port]>
    OPENAI_BASE_PATH=<path>/chat/completions
    OPENAI_API_KEY=<key>

`--output-format stream-json` emits one JSON event per line. The agent mirrors
stdout and stderr to `tmp/goose.jsonl` and `tmp/goose.err` so the runner can
serve the transcript to the app while the job is still running. The last
assistant text becomes the job's answer; files goose writes under
/workspace/output are collected by the runner.

Exit codes (the runner maps any non-zero exit to a failed job):
    0   result written
    10  goose could not be started or the request setup is invalid
    11  goose failed, or its output contained no assistant answer
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.parse
from itertools import islice
from pathlib import Path

WORKSPACE = os.environ.get("NESTLING_WORKSPACE", "/workspace")
INPUT_DIR = os.path.join(WORKSPACE, "input")
OUTPUT_DIR = os.path.join(WORKSPACE, "output")
TMP_DIR = os.path.join(WORKSPACE, "tmp")
GOOSE_BIN = os.environ.get("NESTLING_GOOSE_BIN", "goose")
MAX_TURNS = os.environ.get("NESTLING_GOOSE_MAX_TURNS", "40")
TRUST_BUNDLE = os.environ.get(
    "NESTLING_TRUST_BUNDLE", "/run/ate/egress-trust-bundle/trust-bundle.pem"
)
# The egress gateway replaces this placeholder with the real credential; the
# actor never holds the secret. goose only needs a non-empty value so it sends
# the Authorization header that the policy names.
API_KEY_PLACEHOLDER = "injected-by-egress-gateway"
ACTOR_HEADER = "x-nestling-actor"
ACTOR_PLACEHOLDER = "injected-by-egress-gateway"

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
JSON_START = re.compile(r"[{\[]")
BUILTIN_EXTENSIONS = ("developer",)
EXTENSION_SPECS = tuple(
    item.strip()
    for item in os.environ.get("NESTLING_GOOSE_EXTENSIONS", "").split(",")
    if item.strip()
)
SKILLS_DIR = os.environ.get("NESTLING_GOOSE_SKILLS_DIR", "")
TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-01")
TOOL_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
SUBAGENT_SESSION = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
SUBAGENT_RUNNING = re.compile(r"Running subagent ([A-Za-z0-9_][A-Za-z0-9_.-]{0,63})(?: \(|$)")
SUBAGENT_COMPLETED = re.compile(r"Subagent ([A-Za-z0-9_][A-Za-z0-9_.-]{0,63}) completed")
DELEGATED_TO = re.compile(r"Delegated to subagent ([A-Za-z0-9_][A-Za-z0-9_.-]{0,63})\b")
SKILL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
SKILL_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,31}")
MAX_TOOLS = 64
MAX_SKILLS = 32
MAX_SKILL_ENTRIES_PER_ROOT = 128
MAX_FRONTMATTER_BYTES = 8192
TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


def validated_traceparent(value: object) -> str | None:
    match = TRACEPARENT.fullmatch(value) if isinstance(value, str) else None
    if match and int(match[1], 16) and int(match[2], 16):
        return value
    return None


def write_result(result_path: str, result: dict, telemetry: dict | None) -> None:
    if telemetry is not None:
        result["telemetry"] = telemetry
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f)


def fail(code: int, message: str, result_path: str, telemetry: dict | None = None) -> int:
    write_result(result_path, {"error": message[:4000]}, telemetry)
    return code


def _log_path(name: str) -> str:
    return os.path.join(TMP_DIR, name)


def _tail(path: str, limit: int = 3000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()[-limit:].strip()
    except OSError:
        return ""


def _pump(stream, path: str) -> None:
    """Mirror one goose pipe to disk line by line so the app can tail it."""
    with open(path, "ab", buffering=0) as out:
        for line in iter(stream.readline, ""):
            out.write(ANSI.sub("", line).encode("utf-8", "replace"))


def run_goose(command: list[str], env: dict) -> int:
    """Run goose with its transcript redirected straight to files.

    Direct redirection avoids a reader-thread race: `proc.wait()` returns only
    after the child has written and closed its stdout, so the parser sees the
    complete stream-json file. Rust's stdout is line-buffered, so the app can
    still tail the file while the run is in progress.
    """
    os.makedirs(TMP_DIR, exist_ok=True)
    with open(_log_path("goose.jsonl"), "wb") as stdout, \
            open(_log_path("goose.err"), "wb") as stderr:
        proc = subprocess.Popen(
            command,
            cwd=WORKSPACE,
            env=env,
            stdout=stdout,
            stderr=stderr,
        )
        return proc.wait()


class _StreamAccumulator:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.usage: dict = {}
        self.status: str | None = None
        self.error: str | None = None
        self.complete = False

    def add(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "message" and isinstance(event.get("message"), dict):
            self.messages.append(event["message"])
        elif kind == "complete":
            self.complete = True
            self.usage = token_usage(event)
            if isinstance(event.get("status"), str):
                self.status = event["status"]
        elif kind == "error":
            message = event.get("message") or event.get("error")
            if isinstance(message, str):
                self.error = message

    def payload(self) -> dict:
        metadata = dict(self.usage)
        if self.status is not None:
            metadata["status"] = self.status
        return {"messages": self.messages, "metadata": metadata}


def parse_stream(path: str, wait_seconds: float = 2.0) -> tuple[dict, str | None, str | None]:
    """Read goose stream-json, waiting briefly for the terminal `complete`.

    A child process of goose can flush its last message after the main process
    exits. Parsing immediately would then see a partial transcript and pick the
    wrong assistant text. The `complete` event marks the end of the stream.
    """
    deadline = time.monotonic() + wait_seconds
    while True:
        accumulator = _StreamAccumulator()
        try:
            with open(path, encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    line = ANSI.sub("", line).strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(event, dict):
                        accumulator.add(event)
        except OSError as exc:
            return accumulator.payload(), None, f"cannot read goose stream: {exc}"
        if accumulator.complete or time.monotonic() >= deadline:
            return accumulator.payload(), accumulator.status, accumulator.error
        time.sleep(0.1)


def build_prompt(job: dict) -> str:
    lines = [
        f"You are working inside {WORKSPACE}.",
        "",
        "Instruction:",
        job["instruction"].strip(),
        "",
        "Input files are already present here:",
    ]
    inputs = job.get("inputs") or []
    if inputs:
        for entry in inputs:
            lines.append(f"- {INPUT_DIR}/{entry['name']} ({entry['size']} bytes)")
    else:
        lines.append("- (none)")
    lines += [
        "",
        f"IMPORTANT: every file you create must be written to {OUTPUT_DIR}/ "
        "(that absolute directory, not the workspace root). Files written "
        "anywhere else are not part of the result.",
        f"Do not write outside {WORKSPACE}. When you are done, reply with a "
        "short summary of what you did.",
    ]
    return "\n".join(lines)


def goose_env(model: dict, traceparent: object = None) -> dict:
    parsed = urllib.parse.urlparse(model["base_url"])
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("model base_url must be an absolute http(s) URL")
    base_path = (parsed.path or "").strip("/")
    if not base_path:
        base_path = "v1"
    env = os.environ.copy()
    env.update(
        {
            "GOOSE_PROVIDER": "openai",
            "GOOSE_MODEL": model["model"],
            "OPENAI_HOST": f"{parsed.scheme}://{parsed.netloc}",
            "OPENAI_BASE_PATH": base_path + "/chat/completions",
            "GOOSE_DISABLE_KEYRING": "1",
            "GOOSE_MODE": "auto",
            "HOME": os.path.join(WORKSPACE, "tmp", "goose-home"),
            "XDG_CONFIG_HOME": os.path.join(WORKSPACE, "tmp", "goose-home", ".config"),
            "NO_COLOR": "1",
            "TERM": "dumb",
            "PYTHONUNBUFFERED": "1",
            "OPENAI_API_KEY": API_KEY_PLACEHOLDER,
            # Trust the egress gateway's MITM CA (projected systemInfo volume).
            "SSL_CERT_FILE": TRUST_BUNDLE,
        }
    )
    # Do not inherit or merge custom headers; only our validated values are
    # sent. The actor header is a placeholder for the egress gateway.
    env.pop("OPENAI_CUSTOM_HEADERS", None)
    headers = [f"{ACTOR_HEADER}={ACTOR_PLACEHOLDER}"]
    if traceparent := validated_traceparent(traceparent):
        headers.insert(0, f"traceparent={traceparent}")
    env["OPENAI_CUSTOM_HEADERS"] = ",".join(headers)
    os.makedirs(env["HOME"], exist_ok=True)
    return env


def extract_json(text: str) -> dict | None:
    decoder = json.JSONDecoder()
    end = 0
    fallback = None
    while match := JSON_START.search(text, end):
        try:
            obj, end = decoder.raw_decode(text, match.start())
        except (ValueError, RecursionError):
            end = match.end()
            continue
        if isinstance(obj, dict) and isinstance(obj.get("messages"), list):
            if "metadata" in obj:
                return obj
            if fallback is None:
                fallback = obj
    return fallback


def as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def identifier(value: object, pattern: re.Pattern) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def bounded_int(value: object, maximum: int) -> int | None:
    return value if type(value) is int and 0 <= value <= maximum else None


def timestamp(value: object) -> int | None:
    return bounded_int(value, 253402300799)  # Last Unix second representable in year 9999.


def token_usage(metadata: object) -> dict:
    metadata = as_dict(metadata)
    # Absence is not zero; retain only counters Goose actually reported.
    return {key: count for key in TOKEN_FIELDS
            if (count := bounded_int(metadata.get(key), (1 << 53) - 1)) is not None}


def skill_fields(value: dict, name_key: str, version_key: str) -> dict:
    if not (name := identifier(value.get(name_key), SKILL_NAME)):
        return {}
    fields = {name_key: name}
    if version := identifier(value.get(version_key), SKILL_VERSION):
        fields[version_key] = version
    return fields


def sanitize_telemetry(value: object) -> dict:
    """Allowlist the wire shape, including when reading it back from the workspace."""
    value = as_dict(value)
    tools = []
    for tool in as_list(value.get("tools"))[:MAX_TOOLS]:
        tool = as_dict(tool)
        if not (name := identifier(tool.get("name"), TOOL_NAME)):
            continue
        status = tool.get("status")
        entry = {
            "name": name,
            "status": status if status in ("ok", "error") else "unknown",
            "started_at": timestamp(tool.get("started_at")),
            "ended_at": timestamp(tool.get("ended_at")),
        }
        if name == "load_skill":
            entry.update(skill_fields(tool, "skill", "skill_version"))
        if name == "delegate":
            if session := identifier(tool.get("subagent_session_id"), SUBAGENT_SESSION):
                entry["subagent_session_id"] = session
            if isinstance(tool.get("subagent_foreground"), bool):
                entry["subagent_foreground"] = tool["subagent_foreground"]
            for key in ("subagent_started_at", "subagent_ended_at"):
                if (stamp := timestamp(tool.get(key))) is not None:
                    entry[key] = stamp
        tools.append(entry)
    skills = [
        fields for item in as_list(value.get("skills_configured"))[:MAX_SKILLS]
        if (fields := skill_fields(as_dict(item), "name", "version"))
    ]
    return {"tools": tools, "skills_configured": skills, "usage": token_usage(value.get("usage"))}


def skill_frontmatter(path: Path) -> dict:
    """Read simple top-level scalars only, not YAML documents or skill bodies."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return {}
        with path.open("rb") as f:
            data = f.read(MAX_FRONTMATTER_BYTES + 1)
        if len(data) > MAX_FRONTMATTER_BYTES:
            # Discard the last partial line instead of accepting a clipped delimiter.
            data = data[:MAX_FRONTMATTER_BYTES].rpartition(b"\n")[0]
        lines = data.split(b"\n")
        if lines[0].rstrip(b"\r") != b"---":
            return {}
        end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip(b"\r") == b"---"), None)
        if end is None:
            return {}
        header = [line.rstrip(b"\r").decode("utf-8") for line in lines[1:end]]
    except (OSError, UnicodeError):
        return {}

    fields = {}
    for key, pattern in (("name", SKILL_NAME), ("version", SKILL_VERSION)):
        matches = [(i, line[len(key) + 1:]) for i, line in enumerate(header) if line.startswith(key + ":")]
        if len(matches) != 1:
            continue
        i, raw = matches[0]
        scalar = re.fullmatch(r"[ \t]+(['\"]?)([A-Za-z0-9_.:+-]+)\1(?:[ \t]+#.*)?[ \t]*", raw)
        if not scalar or not (value := identifier(scalar[2], pattern)):
            continue
        if not scalar[1] and value.lower() in ("null", "true", "false"):
            continue
        following = next((line for line in header[i + 1:] if line.strip() and not line.lstrip().startswith("#")), "")
        if not following.startswith((" ", "\t")):
            fields[key] = value
    return fields if "name" in fields else {}


def configured_extension_names() -> list[str]:
    names = list(BUILTIN_EXTENSIONS)
    for spec in EXTENSION_SPECS:
        name = spec.split(":", 1)[0].strip()
        if name:
            names.append(name)
    return names


def seed_skills() -> None:
    """Copy image-provided skills into the workspace Goose scans."""
    if not SKILLS_DIR:
        return
    source = Path(SKILLS_DIR)
    if not source.is_dir():
        return
    destination = Path(WORKSPACE) / ".agents" / "skills"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True)


def configured_skills(cwd: str, env: dict) -> list:
    """Snapshot a bounded subset of Goose's skill roots before the job can write files."""
    home = Path(env["HOME"])
    config = Path(env["XDG_CONFIG_HOME"])
    roots = [
        (Path(cwd), ".agents/skills"),
        (Path(cwd), ".goose/skills"),
        (Path(cwd), ".claude/skills"),
        (home, ".agents/skills"),
        (config, "goose/skills"),
        (home, ".claude/skills"),
        (home, ".config/agents/skills"),
    ]
    skills = {}
    for base, relative in roots:
        root = base / relative
        try:
            # Only inspect the named roots and immediate skill directories; no symlinks.
            if any((base / part).is_symlink() for part in (Path(relative), *Path(relative).parents)):
                continue
            with os.scandir(root) as entries:
                for entry in islice(entries, MAX_SKILL_ENTRIES_PER_ROOT):
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if skill := skill_frontmatter(Path(entry.path) / "SKILL.md"):
                        skills.setdefault(skill["name"], skill)
                        if len(skills) == MAX_SKILLS:
                            return sorted(skills.values(), key=lambda item: item["name"])
        except OSError:
            continue
    return sorted(skills.values(), key=lambda item: item["name"])


def response_status(result: dict) -> str:
    if result.get("status") == "error":
        return "error"
    if result.get("status") == "success":
        is_error = as_dict(result.get("value")).get("isError")
        if is_error is True:
            return "error"
        if is_error is False:
            return "ok"
    return "unknown"


def subagent_notification(part: dict) -> tuple[str, str] | None:
    """Return (\"start\"|\"end\", session_id) for goose subagent notifications."""
    if part.get("type") != "systemNotification" or part.get("notificationType") != "inlineMessage":
        return None
    msg = part.get("msg")
    if not isinstance(msg, str):
        return None
    if match := SUBAGENT_RUNNING.match(msg):
        return "start", match.group(1)
    if match := SUBAGENT_COMPLETED.fullmatch(msg):
        return "end", match.group(1)
    return None


def subagent_session(result: dict) -> tuple[str | None, bool | None]:
    """Extract the session id and foreground flag from a delegate tool result."""
    value = as_dict(result.get("value"))
    meta = as_dict(value.get("_meta"))
    session = identifier(meta.get("subagent_session_id"), SUBAGENT_SESSION)
    if session is None:
        for content in as_list(value.get("content")):
            text = as_dict(content).get("text")
            if isinstance(text, str):
                if match := DELEGATED_TO.search(text):
                    if identified := identifier(match.group(1), SUBAGENT_SESSION):
                        session = identified
                        break
    foreground = meta.get("foreground_subagent")
    return session, foreground if isinstance(foreground, bool) else None


def extract_telemetry(payload: dict, skills: list) -> dict:
    tools = []
    pending = {}
    subagent_times: dict[str, dict[str, int]] = {}
    versions = {skill["name"]: skill.get("version") for skill in skills}
    for message in as_list(payload.get("messages")):
        message = as_dict(message)
        created = timestamp(message.get("created"))
        for part in as_list(message.get("content")):
            part = as_dict(part)
            if notification := subagent_notification(part):
                event, session = notification
                if SUBAGENT_SESSION.fullmatch(session):
                    times = subagent_times.setdefault(session, {})
                    if created is not None:
                        times[event] = created
                continue
            call_id = part.get("id")
            if not isinstance(call_id, str) or not 0 < len(call_id) <= 256:
                continue
            if part.get("type") == "toolRequest":
                if call_id in pending:
                    # Overlapping requests with the same ID cannot prove either succeeded.
                    pending[call_id] = None
                    continue
                if len(tools) >= MAX_TOOLS:
                    continue
                call = as_dict(part.get("toolCall"))
                if call.get("status") != "success":
                    continue
                value = as_dict(call.get("value"))
                if not (name := identifier(value.get("name"), TOOL_NAME)):
                    continue
                tool = {"name": name, "status": "unknown", "started_at": created, "ended_at": None}
                if name == "load_skill":
                    # A slash suffix is a supporting-file read, not a skill body load.
                    # A skill label describes the attempt; only 'ok' proves activation.
                    if skill := identifier(as_dict(value.get("arguments")).get("name"), SKILL_NAME):
                        tool["skill"] = skill
                        if version := versions.get(skill):
                            tool["skill_version"] = version
                tools.append(tool)
                pending[call_id] = tool
            elif part.get("type") == "toolResponse" and call_id in pending:
                result = as_dict(part.get("toolResult"))
                if not result:
                    continue
                tool = pending.pop(call_id)
                if tool is not None:
                    tool["status"] = response_status(result)
                    tool["ended_at"] = created
                    if tool["name"] == "delegate":
                        session, foreground = subagent_session(result)
                        if session is not None:
                            tool["subagent_session_id"] = session
                        if foreground is not None:
                            tool["subagent_foreground"] = foreground
    for tool in tools:
        if session := tool.get("subagent_session_id"):
            times = subagent_times.get(session, {})
            if "start" in times:
                tool["subagent_started_at"] = times["start"]
            if "end" in times:
                tool["subagent_ended_at"] = times["end"]
    return {"tools": tools, "skills_configured": skills, "usage": token_usage(payload.get("metadata"))}


def final_answer(payload: dict) -> str:
    for message in reversed(as_list(payload.get("messages"))):
        message = as_dict(message)
        if message.get("role") != "assistant":
            continue
        parts = [
            part["text"]
            for part in as_list(message.get("content"))
            if isinstance(part, dict) and part.get("type") == "text"
            and isinstance(part.get("text"), str) and part["text"]
        ]
        text = "\n".join(parts).strip()
        if text:
            return text
    return ""


def main() -> int:
    job_path, result_path = sys.argv[1], sys.argv[2]
    try:
        with open(job_path, encoding="utf-8") as f:
            job = json.load(f)
        env = goose_env(job["model"], job.get("traceparent"))
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
        return fail(10, f"invalid job: {exc}", result_path)

    seed_skills()
    command = [
        GOOSE_BIN,
        "run",
        "--no-session",
        "-q",
        "--output-format",
        "stream-json",
        *(arg for name in BUILTIN_EXTENSIONS for arg in ("--with-builtin", name)),
        *(arg for spec in EXTENSION_SPECS for arg in ("--with-extension", spec)),
        "--max-turns",
        MAX_TURNS,
        "-t",
        build_prompt(job),
    ]
    if os.environ.get("NESTLING_GOOSE_DEBUG") == "1":
        command.append("--debug")
    skills = configured_skills(WORKSPACE, env)
    try:
        returncode = run_goose(command, env)
    except OSError as exc:
        return fail(10, f"cannot start goose: {exc}", result_path)

    payload, status, stream_error = parse_stream(_log_path("goose.jsonl"))
    telemetry = None
    if payload["messages"] or payload["metadata"]:
        try:
            telemetry = extract_telemetry(payload, skills)
        except Exception:
            # Observability is best effort and cannot determine the job outcome.
            pass

    if returncode != 0:
        message = f"goose exited with code {returncode}"
        if stream_error:
            message += f": {stream_error}"
        elif not payload["messages"]:
            # Keep the existing diagnostic for early failures with no transcript.
            detail = _tail(_log_path("goose.err")) or _tail(_log_path("goose.jsonl"))
            if detail:
                message += f": {detail}"
        return fail(11, message, result_path, telemetry)
    if stream_error:
        return fail(11, stream_error, result_path, telemetry)
    if not payload["messages"]:
        return fail(11, "goose produced no stream-json result", result_path, telemetry)
    if isinstance(status, str) and status != "completed":
        return fail(11, "goose reported a non-completed status", result_path, telemetry)

    answer = final_answer(payload)
    if not answer:
        return fail(11, "goose returned no assistant answer", result_path, telemetry)

    write_result(result_path, {"answer": answer}, telemetry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
