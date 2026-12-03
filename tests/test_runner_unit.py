"""Focused Runner tests without starting the HTTP server or a real agent."""

import json
import subprocess

import pytest

from runner import runner as runner_module


def _workspace(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    output = workspace / "output"
    tmp = workspace / "tmp"
    output.mkdir(parents=True)
    tmp.mkdir(parents=True)
    monkeypatch.setattr(runner_module, "WORKSPACE", str(workspace))
    monkeypatch.setattr(runner_module, "OUTPUT_DIR", str(output))
    monkeypatch.setattr(runner_module, "TMP_DIR", str(tmp))
    monkeypatch.setattr(runner_module, "reset_workspace", lambda: None)
    return workspace, output, tmp


def _job(**overrides):
    body = {
        "instruction": "test",
        "model": {"base_url": "http://model/v1", "model": "test"},
        "timeout_seconds": 30,
    }
    body.update(overrides)
    return body


def test_parse_json_object_rejects_non_objects_and_bad_json():
    assert runner_module.parse_json_object(b'{"x":1}') == {"x": 1}
    with pytest.raises(ValueError, match="JSON object"):
        runner_module.parse_json_object(b"[]")
    with pytest.raises(ValueError, match="invalid JSON"):
        runner_module.parse_json_object(b"{")


def test_prepare_accepts_and_stores_output_limits(tmp_path, monkeypatch):
    _workspace(tmp_path, monkeypatch)
    runner = runner_module.Runner()

    runner.prepare(_job(max_output_files=3, max_output_file_bytes=1234))

    assert runner.job["max_output_files"] == 3
    assert runner.job["max_output_file_bytes"] == 1234
    assert runner.state == "prepared"


@pytest.mark.parametrize("timeout", [{}, [], True, 0, -1, "soon"])
def test_prepare_rejects_invalid_timeout(tmp_path, monkeypatch, timeout):
    _workspace(tmp_path, monkeypatch)
    runner = runner_module.Runner()
    with pytest.raises(ValueError, match="timeout_seconds"):
        runner.prepare(_job(timeout_seconds=timeout))


def test_start_failure_marks_runner_failed_and_returns_an_error(tmp_path, monkeypatch):
    workspace, _, _ = _workspace(tmp_path, monkeypatch)
    monkeypatch.chdir(workspace)
    runner = runner_module.Runner()
    runner.prepare(_job())

    def fail_popen(*args, **kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(runner_module.subprocess, "Popen", fail_popen)

    with pytest.raises(ValueError, match="could not start agent"):
        runner.start()
    assert runner.state == "failed"
    assert runner.thread is None
    assert "spawn failed" in runner.error


def test_cancel_marks_running_job_even_before_proc_is_assigned():
    runner = runner_module.Runner()
    runner.state = "running"
    runner.proc = None

    assert runner.cancel() == {"state": "running"}
    assert runner.cancel_requested is True


def test_agent_env_forwards_documented_goose_settings(monkeypatch):
    monkeypatch.setenv("NESTLING_GOOSE_BIN", "/opt/goose")
    monkeypatch.setenv("NESTLING_GOOSE_MAX_TURNS", "12")
    monkeypatch.setenv("NESTLING_GOOSE_DEBUG", "1")
    monkeypatch.setenv("NESTLING_TRUST_BUNDLE", "/certs/custom.pem")
    runner = runner_module.Runner()

    env = runner._agent_env()

    assert env["NESTLING_GOOSE_BIN"] == "/opt/goose"
    assert env["NESTLING_GOOSE_MAX_TURNS"] == "12"
    assert env["NESTLING_GOOSE_DEBUG"] == "1"
    assert env["NESTLING_TRUST_BUNDLE"] == "/certs/custom.pem"


def test_collect_outputs_uses_job_specific_limits(tmp_path, monkeypatch):
    _, output, tmp = _workspace(tmp_path, monkeypatch)
    (tmp / "result.json").write_text(json.dumps({"answer": "ok"}), encoding="utf-8")
    (output / "one.txt").write_text("1", encoding="utf-8")
    (output / "two.txt").write_text("2", encoding="utf-8")
    runner = runner_module.Runner()
    runner.job = {"max_output_files": 1, "max_output_file_bytes": 10}

    assert runner._collect_outputs() == "too many output files"


def test_output_path_resolves_root_candidates_and_ignores_reserved_entries(
    tmp_path, monkeypatch
):
    workspace, output, _ = _workspace(tmp_path, monkeypatch)
    (output / "result.txt").write_text("out", encoding="utf-8")
    (workspace / "stray.txt").write_text("root", encoding="utf-8")

    assert runner_module.output_path("result.txt") == str(output / "result.txt")
    assert runner_module.output_path("stray.txt") == str(workspace / "stray.txt")
    assert runner_module.output_path("tmp") is None
    with pytest.raises(ValueError):
        runner_module.output_path("../secret")


def test_kill_reaps_after_sigkill(monkeypatch):
    class Proc:
        pid = 123

        def __init__(self):
            self.waits = 0
            self.returncode = None

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("agent", timeout)
            self.returncode = -9
            return -9

    proc = Proc()
    signals = []
    runner = runner_module.Runner()
    runner.proc = proc
    monkeypatch.setattr(runner_module.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(runner_module.os, "killpg", lambda pid, sig: signals.append(sig))

    runner._kill()

    assert signals == [runner_module.signal.SIGTERM, runner_module.signal.SIGKILL]
    assert proc.waits == 2
    assert proc.returncode == -9


def test_agent_env_forwards_rea_settings(monkeypatch):
    monkeypatch.setenv("NESTLING_GOOSE_EXTENSIONS", "rea:/opt/gaensestall/rea-mcp")
    monkeypatch.setenv("NESTLING_GOOSE_SKILLS_DIR", "/opt/gaensestall/sandbox-skills")
    monkeypatch.setenv("GHIDRA_INSTALL_DIR", "/opt/ghidra")
    runner = runner_module.Runner()

    env = runner._agent_env()

    assert env["NESTLING_GOOSE_EXTENSIONS"] == "rea:/opt/gaensestall/rea-mcp"
    assert env["NESTLING_GOOSE_SKILLS_DIR"] == "/opt/gaensestall/sandbox-skills"
    assert env["GHIDRA_INSTALL_DIR"] == "/opt/ghidra"


def test_seed_skills_copies_image_skills_into_the_workspace(tmp_path, monkeypatch):
    from runner import agent as agent_module

    source = tmp_path / "image-skills"
    (source / "rea").mkdir(parents=True)
    (source / "rea" / "SKILL.md").write_text("---\nname: rea\n---\n", encoding="utf-8")
    workspace = tmp_path / "workspace"
    monkeypatch.setattr(agent_module, "WORKSPACE", str(workspace))
    monkeypatch.setattr(agent_module, "SKILLS_DIR", str(source))

    agent_module.seed_skills()

    assert (workspace / ".agents" / "skills" / "rea" / "SKILL.md").is_file()
