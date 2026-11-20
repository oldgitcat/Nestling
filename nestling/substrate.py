"""Small Substrate adapter.

One job = one actor = one microVM. The adapter only wraps the operations the
MVP needs: create an actor from the runner template, attach its egress policy,
open a local tunnel to it, delete it, and list actors for reconciliation.

It shells out to `kubectl-ate`, which is the supported client for the ate API.
In-cluster it builds a kubeconfig from the pod's projected ServiceAccount
token, exactly like the ephemeral-job example.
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
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
RUNNER_PORT = 8080


def actor_name_for(job_id: str) -> str:
    return f"nestling-job-{job_id}"


@dataclass
class RunnerEndpoint:
    base_url: str
    _close: callable

    def close(self) -> None:
        self._close()


class SubstrateAdapter(Protocol):
    def create_actor(self, actor: str) -> None: ...
    def apply_egress_policy(self, actor: str) -> None: ...
    def open_proxy(self, actor: str) -> RunnerEndpoint: ...
    def delete_actor(self, actor: str) -> None: ...
    def list_actors(self) -> list[str]: ...
    def close(self) -> None: ...


class KubectlAteAdapter:
    def __init__(
        self,
        *,
        kubectl_ate: str,
        atespace: str,
        template: str,
        model_host: str,
        model_port: int = 443,
        model_tls: bool = True,
        credential_uri: str = "",
        kubeconfig: str = "",
    ) -> None:
        self.kubectl_ate = kubectl_ate
        self.atespace = atespace
        self.template = template
        self.model_host = model_host
        self.model_port = model_port
        self.model_tls = model_tls
        self.credential_uri = credential_uri
        self.kubeconfig = kubeconfig
        self._tmpdir = tempfile.mkdtemp(prefix="nestling-adapter-")
        self._kubeconfig_path = self._resolve_kubeconfig()
        self._port_lock = threading.Lock()
        self._reserved_ports: set[int] = set()

    def _resolve_kubeconfig(self) -> str:
        if self.kubeconfig:
            return self.kubeconfig
        if os.path.exists(os.path.join(SA_DIR, "token")) and os.path.exists(os.path.join(SA_DIR, "ca.crt")):
            path = os.path.join(self._tmpdir, "kubeconfig")
            with open(path, "w", encoding="utf-8") as f:
                f.write(
                    "apiVersion: v1\nkind: Config\n"
                    "clusters:\n- name: in-cluster\n  cluster:\n"
                    "    server: https://kubernetes.default.svc\n"
                    f"    certificate-authority: {SA_DIR}/ca.crt\n"
                    "users:\n- name: in-cluster\n  user:\n"
                    f"    tokenFile: {SA_DIR}/token\n"
                    "contexts:\n- name: in-cluster\n  context:\n"
                    "    cluster: in-cluster\n    user: in-cluster\n"
                    "current-context: in-cluster\n"
                )
            return path
        return ""

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        if self._kubeconfig_path:
            env["KUBECONFIG"] = self._kubeconfig_path
        return env

    def _run(self, args: list[str], timeout: float = 120) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.kubectl_ate, *args],
            env=self._env(),
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def _actor_args(self) -> list[str]:
        return ["-a", self.atespace]

    def create_actor(self, actor: str) -> None:
        result = self._run(
            ["create", "actor", actor, *self._actor_args(), "--template", self.template]
        )
        if result.returncode != 0 and "already exists" not in (result.stderr + result.stdout).lower():
            raise RuntimeError(f"create actor failed: {result.stderr.strip() or result.stdout.strip()}")

    def apply_egress_policy(self, actor: str) -> None:
        # One file per actor: two concurrent jobs must not overwrite each
        # other's policy between write and `kubectl-ate create`.
        policy = Path(self._tmpdir) / f"egress-policy-{actor}.yaml"
        policy.write_text(self._egress_policy(), encoding="utf-8")
        result = self._run(
            ["create", "egress-policy", actor, *self._actor_args(), "-f", str(policy)]
        )
        if result.returncode != 0 and "already exists" not in (result.stderr + result.stdout).lower():
            raise RuntimeError(f"create egress policy failed: {result.stderr.strip() or result.stdout.strip()}")

    def _egress_policy(self) -> str:
        """The one egress rule the actor gets: the model endpoint and nothing else.

        For a plain-HTTP endpoint (agentgateway in front of the provider) the
        rule only opens the destination. For HTTPS it also makes the gateway
        replace the placeholder Authorization header with the real credential,
        which the sandbox never sees.
        """
        header = (
            "metadata:\n"
            f"  atespace: {self.atespace}\n"
            "  name: default\n"
            "rules:\n"
        )
        if not self.model_tls:
            return header + (
                "  - http:\n"
                "      hostnames:\n"
                f"        - {self.model_host}\n"
                "      ports:\n"
                "        numbers:\n"
                f"          - {self.model_port}\n"
            )
        return header + (
            "  - https:\n"
            "      hostnames:\n"
            f"        - {self.model_host}\n"
            "      effects:\n"
            "        replaceHeaders:\n"
            "          - header: Authorization\n"
            "            prefix: 'Bearer '\n"
            f"            credentialUri: {self.credential_uri}\n"
        )

    def open_proxy(self, actor: str, *, timeout: float = 180) -> RunnerEndpoint:
        port = self._allocate_port()
        try:
            proc = subprocess.Popen(
                [
                    self.kubectl_ate,
                    "proxy",
                    "actor",
                    actor,
                    *self._actor_args(),
                    "--address",
                    "127.0.0.1",
                    f"{port}:{RUNNER_PORT}",
                ],
                env=self._env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception:
            self._release_port(port)
            raise
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                self._release_port(port)
                raise RuntimeError("runner proxy exited before it was ready")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                time.sleep(0.3)
        else:
            _terminate(proc)
            self._release_port(port)
            raise RuntimeError("runner proxy did not become ready")

        def close() -> None:
            _terminate(proc)
            self._release_port(port)

        return RunnerEndpoint(base_url=f"http://127.0.0.1:{port}", _close=close)

    def _allocate_port(self) -> int:
        with self._port_lock:
            while True:
                port = _free_port()
                if port not in self._reserved_ports:
                    self._reserved_ports.add(port)
                    return port

    def _release_port(self, port: int) -> None:
        with self._port_lock:
            self._reserved_ports.discard(port)

    def delete_actor(self, actor: str) -> None:
        result = self._run(["delete", "actor", actor, *self._actor_args()])
        if result.returncode != 0 and "not found" not in (result.stderr + result.stdout).lower():
            raise RuntimeError(f"delete actor failed: {result.stderr.strip() or result.stdout.strip()}")

    def list_actors(self) -> list[str]:
        result = self._run(["get", "actor", *self._actor_args(), "-o", "json"])
        if result.returncode != 0:
            raise RuntimeError(f"list actors failed: {result.stderr.strip() or result.stdout.strip()}")
        import json

        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"list actors returned invalid JSON: {exc}") from exc
        items = payload if isinstance(payload, list) else payload.get("actors", [])
        names = []
        for item in items:
            name = item.get("name") or (item.get("metadata") or {}).get("name")
            if name:
                names.append(name)
        return names

    def close(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)


class FakeSubstrate:
    """Clearly marked test double: runs the real runner script locally.

    No Kubernetes, no microVM. Used by the automated tests only.
    """

    def __init__(self, runner_script: Path, agent_script: Path) -> None:
        self.runner_script = runner_script
        self.agent_script = agent_script
        self._procs: dict[str, tuple[subprocess.Popen, int]] = {}
        self.created: list[str] = []
        self._lock = threading.RLock()

    def _port(self, actor: str) -> int:
        return self._procs[actor][1]

    def create_actor(self, actor: str) -> None:
        with self._lock:
            self._create_actor_locked(actor)

    def _create_actor_locked(self, actor: str) -> None:
        if actor in self._procs:
            return
        self.created.append(actor)
        port = _free_port(20000, 30000)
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
            _terminate(proc)
            raise RuntimeError("fake runner did not become ready")
        self._procs[actor] = (proc, port)

    def apply_egress_policy(self, actor: str) -> None:
        return None

    def open_proxy(self, actor: str) -> RunnerEndpoint:
        port = self._port(actor)
        return RunnerEndpoint(base_url=f"http://127.0.0.1:{port}", _close=lambda: None)

    def delete_actor(self, actor: str) -> None:
        with self._lock:
            self._delete_actor_locked(actor)

    def _delete_actor_locked(self, actor: str) -> None:
        entry = self._procs.pop(actor, None)
        if entry:
            _terminate(entry[0])

    def list_actors(self) -> list[str]:
        return list(self._procs)

    def close(self) -> None:
        for actor in list(self._procs):
            self.delete_actor(actor)


def _tail(path: str, limit: int = 1000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()[-limit:].strip()
    except OSError:
        return ""


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), 15)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except (ProcessLookupError, PermissionError):
            pass


def _free_port(low: int = 0, high: int = 0) -> int:
    if low == 0:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
    for port in range(low, high):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port in range")
