"""Test double for the Substrate adapter.

Runs the real runner script locally, without Kubernetes or a microVM. It is
imported only by the test suite; production code contains no test double.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Sequence

from nestling.config import EgressRule
from nestling.process import free_port, terminate
from nestling.substrate import RunnerEndpoint


class FakeSubstrate:
    """Clearly marked test double: runs the real runner script locally."""

    def __init__(self, runner_script: Path, agent_script: Path) -> None:
        self.runner_script = runner_script
        self.agent_script = agent_script
        self._procs: dict[str, tuple[subprocess.Popen, int]] = {}
        self._workspaces: dict[str, str] = {}
        self.created: list[str] = []
        self.templates: list[str] = []
        self._lock = threading.RLock()

    def _port(self, actor: str) -> int:
        return self._procs[actor][1]

    def create_actor(self, actor: str, template: str | None = None) -> None:
        with self._lock:
            self.templates.append(template or "")
            self._create_actor_locked(actor)

    def _create_actor_locked(self, actor: str) -> None:
        if actor in self._procs:
            return
        self.created.append(actor)
        port = free_port(20000, 30000)
        workspace = tempfile.mkdtemp(prefix=f"nestling-{actor}-")
        env = dict(os.environ)
        env.update(
            {
                "NESTLING_PORT": str(port),
                "NESTLING_AGENT": str(self.agent_script),
                "NESTLING_WORKSPACE": workspace,
            }
        )
        log_path = os.path.join(workspace, "runner.log")
        log = open(log_path, "wb")
        proc = subprocess.Popen(
            [sys.executable, str(self.runner_script)],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log.close()
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"fake runner exited before it was ready: {_tail(log_path)}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.2)
            else:
                terminate(proc)
                raise RuntimeError("fake runner did not become ready")
        except Exception:
            terminate(proc)
            shutil.rmtree(workspace, ignore_errors=True)
            raise
        self._procs[actor] = (proc, port)
        self._workspaces[actor] = workspace

    def apply_egress_policy(self, actor: str, egress: Sequence[EgressRule] = ()) -> None:
        return None

    def open_proxy(self, actor: str) -> RunnerEndpoint:
        with self._lock:
            port = self._port(actor)
        return RunnerEndpoint(base_url=f"http://127.0.0.1:{port}", _close=lambda: None)

    def delete_actor(self, actor: str) -> None:
        with self._lock:
            self._delete_actor_locked(actor)

    def _delete_actor_locked(self, actor: str) -> None:
        entry = self._procs.pop(actor, None)
        if entry:
            terminate(entry[0])
        workspace = self._workspaces.pop(actor, None)
        if workspace:
            shutil.rmtree(workspace, ignore_errors=True)

    def list_actors(self) -> list[str]:
        with self._lock:
            return list(self._procs)

    def close(self) -> None:
        for actor in self.list_actors():
            self.delete_actor(actor)


def _tail(path: str, limit: int = 1000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            return stream.read()[-limit:].strip()
    except OSError:
        return ""
