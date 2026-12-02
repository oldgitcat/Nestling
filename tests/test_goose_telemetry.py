"""Goose v1.60.2 transcript fixtures; run with stdlib unittest, no Goose required."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner import agent, runner

EPOCH = 1_763_000_000
TRACE = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
MODEL = {"base_url": "https://example.test/v1", "model": "test-model"}
JOB = {"instruction": "Summarize the input", "model": MODEL}
ANSWER = {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}
MCP_OK = {"status": "success", "value": {"isError": False, "content": [
    {"type": "text", "text": "private result"},
]}}


def request(call_id, tool_name, **arguments):
    return {"type": "toolRequest", "id": call_id, "toolCall": {
        "status": "success", "value": {"name": tool_name, "arguments": arguments},
    }}


def response(call_id, result=MCP_OK):
    return {"type": "toolResponse", "id": call_id, "toolResult": result}


def message(role, created, *parts):
    return {"role": role, "created": created, "content": list(parts)}


def stream_text(payload):
    """Turn a single-payload fixture into goose stream-json lines."""
    events = [{"type": "message", "message": item} for item in payload.get("messages", [])]
    metadata = dict(payload.get("metadata") or {})
    events.append({"type": "complete", **metadata})
    return "\n".join(json.dumps(event) for event in events) + "\n"


class GooseTelemetryTests(unittest.TestCase):
    def test_pairs_standalone_responses_and_keeps_only_allowed_fields(self):
        payload = {
            "messages": [
                message("assistant", EPOCH,
                        request("shell", "developer__shell", command="private command"),
                        request_skill("skill", "review"),
                        request_skill("file", "review/references/private.md"),
                        request_skill("failed", "unavailable"),
                        request_skill("mcp-error", "not-loaded"),
                        request_skill("pending", "queued")),
                message("user", EPOCH + 1, response("orphan"), response("file"), response("skill")),
                message("user", EPOCH + 2,
                        response("failed", {"status": "error", "error": "private error"}),
                        response("mcp-error", {"status": "success", "value": {"isError": True}}),
                        response("shell")),
                ANSWER,
            ],
            "metadata": {"status": "completed", "input_tokens": 21, "output_tokens": 5,
                         "total_tokens": 26, "cost_usd": 0.1},
        }
        skills = [{"name": "review", "version": "1.2.3"}, {"name": "unused"}]
        text = 'Goose run {banner}\n[{"messages":[],"metadata":{}}]\n' + json.dumps(payload)
        summary = agent.extract_telemetry(agent.extract_json(text), skills)
        self.assertEqual(summary, {
            "tools": [
                {"name": "developer__shell", "status": "ok", "started_at": EPOCH,
                 "ended_at": EPOCH + 2},
                {"name": "load_skill", "skill": "review", "skill_version": "1.2.3", "status": "ok",
                 "started_at": EPOCH, "ended_at": EPOCH + 1},
                {"name": "load_skill", "status": "ok", "started_at": EPOCH, "ended_at": EPOCH + 1},
                {"name": "load_skill", "skill": "unavailable", "status": "error",
                 "started_at": EPOCH, "ended_at": EPOCH + 2},
                {"name": "load_skill", "skill": "not-loaded", "status": "error",
                 "started_at": EPOCH, "ended_at": EPOCH + 2},
                {"name": "load_skill", "skill": "queued", "status": "unknown",
                 "started_at": EPOCH, "ended_at": None},
            ],
            "skills_configured": skills,
            "usage": {"input_tokens": 21, "output_tokens": 5, "total_tokens": 26},
        })

    def test_delegate_extracts_subagent_session_and_timing(self):
        payload = {"messages": [
            message("assistant", EPOCH, request("d", "delegate", instructions="private")),
            message("assistant", EPOCH + 1, {
                "type": "systemNotification", "notificationType": "inlineMessage",
                "msg": "Running subagent s1 (private task)",
            }),
            message("assistant", EPOCH + 2, {
                "type": "systemNotification", "notificationType": "inlineMessage",
                "msg": "Subagent s1 completed",
            }),
            message("user", EPOCH + 3, response("d", {
                "status": "success",
                "value": {"isError": False, "_meta": {
                    "subagent_session_id": "s1", "foreground_subagent": True,
                }},
            })),
        ]}
        summary = agent.extract_telemetry(payload, [])
        self.assertEqual(summary["tools"], [{
            "name": "delegate", "status": "ok",
            "started_at": EPOCH, "ended_at": EPOCH + 3,
            "subagent_session_id": "s1", "subagent_foreground": True,
            "subagent_started_at": EPOCH + 1, "subagent_ended_at": EPOCH + 2,
        }])
        self.assertEqual(agent.sanitize_telemetry(summary), summary)
        self.assertNotIn("private", json.dumps(summary))

    def test_delegate_falls_back_to_response_text_and_drops_forged_fields(self):
        payload = {"messages": [
            message("assistant", EPOCH, request("d", "delegate", instructions="private")),
            message("user", EPOCH + 1, response("d", {
                "status": "success",
                "value": {"isError": False, "content": [
                    {"type": "text", "text": "Delegated to subagent s2"},
                ]},
            })),
        ]}
        summary = agent.extract_telemetry(payload, [])
        self.assertEqual(summary["tools"][0]["subagent_session_id"], "s2")
        sanitized = agent.sanitize_telemetry({"tools": [{
            "name": "delegate", "status": "ok",
            "subagent_session_id": "bad\nid", "subagent_foreground": "yes",
            "subagent_started_at": True,
        }]})
        self.assertNotIn("subagent_session_id", sanitized["tools"][0])
        self.assertNotIn("subagent_foreground", sanitized["tools"][0])
        self.assertNotIn("subagent_started_at", sanitized["tools"][0])

    def test_malformed_events_do_not_prove_activation(self):
        payload = {"messages": [
            None,
            message("user", EPOCH, response("early")),
            message("assistant", True, request_skill("early", "review"),
                    request_skill("ambiguous", "review"), request_skill("ambiguous", "other"),
                    request_skill("uncertain", "plugin:review"),
                    request_skill("invalid", " bad\nname"), request("long", "a" * 65),
                    {"type": "toolRequest", "id": "bad-call", "toolCall": {"status": "error"}}),
            message("user", "invalid", response("ambiguous"), response("bad-call"), response("invalid"),
                    response("uncertain", {"status": "success", "value": {"isError": 0}})),
            {"content": "invalid"},
        ], "metadata": {"input_tokens": True, "output_tokens": -5, "total_tokens": "15"}}
        summary = agent.extract_telemetry(payload, [])
        self.assertEqual(summary["usage"], {})
        self.assertEqual(summary["skills_configured"], [])
        self.assertEqual([t["status"] for t in summary["tools"]], ["unknown"] * 3 + ["ok"])
        self.assertEqual([t.get("skill") for t in summary["tools"]],
                         ["review", "review", "plugin:review", None])
        self.assertTrue(all(t["started_at"] is None and t["ended_at"] is None for t in summary["tools"]))

    def test_retained_tools_pair_even_when_request_limit_is_reached(self):
        payload = {"messages": [
            message("assistant", EPOCH, *(request(f"id-{i}", "read_file") for i in range(70))),
            message("user", EPOCH + 1, response("id-63"), response("id-69")),
        ]}
        tools = agent.extract_telemetry(payload, [])["tools"]
        self.assertEqual(len(tools), 64)
        self.assertEqual(tools[-1]["status"], "ok")

    def test_inventory_reads_only_explicit_versions_in_real_roots(self):
        with tempfile.TemporaryDirectory() as workspace, patch.object(agent, "WORKSPACE", workspace):
            env = agent.goose_env(MODEL)
            cwd, home = Path(workspace), Path(env["HOME"])
            write_skill(cwd / ".agents/skills/review", "review", 'version: "1.0.0" # release\n')
            write_skill(home / ".config/goose/skills/review", "review", "version: 9.0\n")
            write_skill(home / ".agents/skills/format", "format", body="version: not-frontmatter")
            write_skill(cwd / ".goose/skills/lint", "lint", "version: [1, 2]\n")
            write_skill(cwd / ".goose/skills/check", "check", "version: null\n")
            write_skill(cwd / ".goose/skills/report", "report", "version: 1.0\n  continued\n")
            write_skill(cwd / ".goose/skills/large", "large", "#" * 8192 + "\nversion: 1\n")
            write_skill(cwd / "input/.agents/skills/ignore", "ignore", "version: 1\n")
            (cwd / ".agents/skills/link").symlink_to(cwd / "input/.agents/skills/ignore")
            self.assertEqual(agent.configured_skills(workspace, env), [
                {"name": "check"}, {"name": "format"}, {"name": "lint"}, {"name": "report"},
                {"name": "review", "version": "1.0.0"},
            ])
            for i in range(40):
                write_skill(cwd / f".agents/skills/skill-{i}", f"skill-{i}")
            self.assertEqual(len(agent.configured_skills(workspace, env)), 32)

    def test_traceparent_validation_and_no_inherited_custom_headers(self):
        invalid = [TRACE.upper(), TRACE + "\n", TRACE + ",authorization=private", " " + TRACE,
                   TRACE[:-2] + "00", TRACE.replace("00-", "ff-", 1),
                   f"00-{'0' * 32}-{'1' * 16}-01", f"00-{'1' * 32}-{'0' * 16}-01", True, {}]
        with tempfile.TemporaryDirectory() as workspace, patch.object(agent, "WORKSPACE", workspace), \
                patch.object(runner, "reset_workspace"), \
                patch.dict(os.environ, OPENAI_CUSTOM_HEADERS="authorization=private"):
            self.assertEqual(
                agent.goose_env(MODEL, TRACE)["OPENAI_CUSTOM_HEADERS"],
                f"traceparent={TRACE},x-nestling-actor=injected-by-egress-gateway",
            )
            for trace in [None, *invalid]:
                with self.subTest(trace=trace):
                    instance = runner.Runner()
                    instance.prepare({**JOB, "traceparent": trace})
                    self.assertNotIn("traceparent", instance.job)
                    self.assertEqual(
                        agent.goose_env(MODEL, trace)["OPENAI_CUSTOM_HEADERS"],
                        "x-nestling-actor=injected-by-egress-gateway",
                    )

    def test_agent_telemetry_on_reported_failure_or_missing_answer(self):
        cases = [("error", [ANSWER]), ("completed", [])]
        for status, messages in cases:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as workspace:
                root = Path(workspace)
                tmp = root / "tmp"
                tmp.mkdir()
                job_path, result_path = root / "job.json", root / "result.json"
                job_path.write_text(json.dumps(JOB), encoding="utf-8")
                payload = {"messages": messages, "metadata": {"status": status, "total_tokens": 9}}
                stream = stream_text(payload)

                def fake_run(command, env):
                    (tmp / "goose.jsonl").write_text(stream, encoding="utf-8")
                    return 0

                with patch.object(agent, "WORKSPACE", workspace), \
                        patch.object(agent, "TMP_DIR", str(tmp)), \
                        patch.object(agent, "run_goose", side_effect=fake_run), \
                        patch.object(sys, "argv", ["agent.py", str(job_path), str(result_path)]):
                    self.assertEqual(agent.main(), 11)
                result = json.loads(result_path.read_text(encoding="utf-8"))
                self.assertEqual(result["telemetry"]["usage"]["total_tokens"], 9)
                self.assertNotIn("answer", result)

    def test_telemetry_extraction_failure_does_not_fail_an_answer(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            tmp = root / "tmp"
            tmp.mkdir()
            job_path, result_path = root / "job.json", root / "result.json"
            job_path.write_text(json.dumps(JOB), encoding="utf-8")
            stream = stream_text({"messages": [ANSWER]})

            def fake_run(command, env):
                (tmp / "goose.jsonl").write_text(stream, encoding="utf-8")
                return 0

            with patch.object(agent, "WORKSPACE", workspace), \
                    patch.object(agent, "TMP_DIR", str(tmp)), \
                    patch.object(agent, "run_goose", side_effect=fake_run), \
                    patch.object(sys, "argv", ["agent.py", str(job_path), str(result_path)]), \
                    patch.object(agent, "extract_telemetry", side_effect=ValueError):
                self.assertEqual(agent.main(), 0)
            self.assertEqual(json.loads(result_path.read_text(encoding="utf-8")), {"answer": "Done."})

    def test_runner_job_json_goose_environment_and_terminal_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            goose = root / "fake-goose"
            workspace = root / "workspace"
            work = {key: str(workspace / key.removesuffix("_DIR").lower())
                    for key in ("INPUT_DIR", "OUTPUT_DIR", "TMP_DIR")}
            work.update(WORKSPACE=str(workspace), AGENT=agent.__file__)
            write_skill(workspace / ".agents/skills/summary", "summary", "version: 3\n")
            payload = {"messages": [message("assistant", EPOCH, request_skill("load", "summary")),
                                    message("user", EPOCH + 1, response("load")), ANSWER],
                       "metadata": {"status": "completed", "total_tokens": 7}}
            events = [{"type": "message", "message": item} for item in payload["messages"]]
            events.append({"type": "complete", **payload["metadata"]})
            stream = "\n".join(json.dumps(event) for event in events)
            with patch.multiple(runner, **work), patch.dict(os.environ, NESTLING_GOOSE_BIN=str(goose),
                                                            OPENAI_CUSTOM_HEADERS="authorization=private"):
                instance = runner.Runner()
                for code in (0, 3):
                    with self.subTest(code=code):
                        # Goose's late-created skill must not enter the launch inventory.
                        goose.write_text(
                            f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n"
                            f"assert os.environ['OPENAI_CUSTOM_HEADERS'] == {'traceparent=' + TRACE + ',x-nestling-actor=injected-by-egress-gateway'!r}\n"
                            "assert sys.argv[sys.argv.index('--with-builtin') + 1] == 'developer'\n"
                            "late = Path(os.environ['HOME']) / '.agents/skills/late/SKILL.md'\n"
                            "late.parent.mkdir(parents=True)\n"
                            "late.write_text('---\\nname: late\\n---\\n')\n"
                            f"print({stream!r})\n"
                            f"sys.exit({code})\n", encoding="utf-8",
                        )
                        goose.chmod(0o755)
                        instance.prepare({**JOB, "traceparent": TRACE, "headers": {"authorization": "private"}})
                        self.assertNotIn("telemetry", instance.status())
                        instance.start()
                        instance.thread.join(5)
                        status = instance.status()
                        self.assertEqual(status["state"], "succeeded" if code == 0 else "failed")
                        self.assertEqual(status["extensions_configured"], ["developer"])
                        job = json.loads((workspace / "tmp/job.json").read_text(encoding="utf-8"))
                        self.assertEqual(job["traceparent"], TRACE)
                        self.assertNotIn("headers", job)
                        raw = (workspace / "tmp/result.json").read_text(encoding="utf-8")
                        self.assertNotIn("private result", raw)
                        self.assertEqual(status["telemetry"], json.loads(raw)["telemetry"])
                        self.assertEqual(status["telemetry"]["skills_configured"], [{"name": "summary", "version": "3"}])
                        self.assertEqual(status["telemetry"]["tools"][0]["skill_version"], "3")
                        if code:
                            self.assertEqual(status["error"], "goose exited with code 3")
                        else:
                            self.assertEqual(status["answer"], "Done.")


def request_skill(call_id, name):
    return request(call_id, "load_skill", name=name)


def write_skill(path, name, extra="", body="Use this skill to summarize."):
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Test skill\n{extra}---\n{body}\n", encoding="utf-8",
    )
