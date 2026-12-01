"""Workflow helpers that do not need a database or a running DBOS worker."""

from types import SimpleNamespace

from nestling import workflow
from nestling.runner_client import RunnerError


def test_output_object_keys_are_deterministic_and_do_not_embed_names():
    first = workflow.output_object_key("job-1", "../summary.txt")
    second = workflow.output_object_key("job-1", "../summary.txt")

    assert first == second
    assert first.startswith("outputs/job-1/")
    assert "summary" not in first
    assert first != workflow.output_object_key("job-1", "other.txt")


def test_relay_logs_swallows_runner_errors(monkeypatch):
    class Runner:
        def logs(self, name, offset):
            raise RunnerError("HTTP 500")

    services = SimpleNamespace(loki=SimpleNamespace(enabled=True))
    monkeypatch.setattr(workflow, "_services", services)

    workflow._relay_logs(Runner(), "job-1", {"goose": 0, "err": 0})


def test_relay_logs_swallows_loki_errors(monkeypatch):
    class Runner:
        def logs(self, name, offset):
            return b"line\n", offset + 5

    class Loki:
        enabled = True

        def push(self, **_kwargs):
            raise TypeError("bad payload")

    services = SimpleNamespace(loki=Loki())
    monkeypatch.setattr(workflow, "_services", services)

    workflow._relay_logs(Runner(), "job-1", {"goose": 0, "err": 0})


def test_cancel_quietly_swallows_runner_errors():
    class Runner:
        def cancel(self):
            raise RunnerError("HTTP 409")

    workflow._cancel_quietly(Runner())
