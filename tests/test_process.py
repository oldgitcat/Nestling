"""Process termination helper tests with a synthetic Popen object."""

import subprocess

from nestling.process import terminate


def test_terminate_reaps_after_sigkill(monkeypatch):
    calls = []

    class Proc:
        pid = 321

        def __init__(self):
            self.waits = 0

        def poll(self):
            return None

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("worker", timeout)
            return -9

    proc = Proc()
    monkeypatch.setattr("nestling.process.os.getpgid", lambda pid: pid)
    monkeypatch.setattr("nestling.process.os.killpg", lambda pid, sig: calls.append(sig))

    terminate(proc)

    assert calls == [15, 9]
    assert proc.waits == 2


def test_terminate_does_not_signal_an_exited_process(monkeypatch):
    calls = []

    class Proc:
        def poll(self):
            return 0

        def wait(self, timeout=None):
            raise AssertionError("must not wait for an already exited process")

    monkeypatch.setattr("nestling.process.os.killpg", lambda pid, sig: calls.append(sig))

    terminate(Proc())

    assert calls == []
