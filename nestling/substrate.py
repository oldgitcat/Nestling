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
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from .config import EgressRule
from .process import free_port, terminate

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
RUNNER_PORT = 8080

# The egress gateway replaces the actor's placeholder with a signed Substrate
# actor JWT. agentgateway validates it and records the actor identity.
ACTOR_JWT_HEADER = "X-Nestling-Actor"
ACTOR_JWT_AUDIENCE = "agentgateway"
ACTOR_JWT_SECONDS = 900


def actor_name_for(job_id: str) -> str:
    return f"nestling-job-{job_id}"


@dataclass
class RunnerEndpoint:
    base_url: str
    _close: callable

    def close(self) -> None:
        self._close()


class SubstrateAdapter(Protocol):
    def create_actor(self, actor: str, template: str | None = None) -> None: ...
    def apply_egress_policy(
        self, actor: str, egress: Sequence[EgressRule] = ()
    ) -> None: ...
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

    def create_actor(self, actor: str, template: str | None = None) -> None:
        result = self._run(
            [
                "create",
                "actor",
                actor,
                *self._actor_args(),
                "--template",
                template or self.template,
            ]
        )
        if result.returncode != 0 and "already exists" not in (result.stderr + result.stdout).lower():
            raise RuntimeError(f"create actor failed: {result.stderr.strip() or result.stdout.strip()}")

    def apply_egress_policy(self, actor: str, egress: Sequence[EgressRule] = ()) -> None:
        # One file per actor: two concurrent jobs must not overwrite each
        # other's policy between write and `kubectl-ate create`.
        policy = Path(self._tmpdir) / f"egress-policy-{actor}.yaml"
        policy.write_text(self._egress_policy(egress), encoding="utf-8")
        try:
            result = self._run(
                ["create", "egress-policy", actor, *self._actor_args(), "-f", str(policy)]
            )
            if result.returncode != 0 and "already exists" not in (result.stderr + result.stdout).lower():
                raise RuntimeError(
                    f"create egress policy failed: {result.stderr.strip() or result.stdout.strip()}"
                )
        finally:
            policy.unlink(missing_ok=True)

    def _egress_policy(self, egress: Sequence[EgressRule] = ()) -> str:
        """The egress rules the actor gets.

        The model endpoint is always open. For a plain-HTTP endpoint
        (agentgateway in front of the provider) the rule only opens the
        destination. For HTTPS it also makes the gateway replace the
        placeholder Authorization header with the real credential, which
        the sandbox never sees.

        Each profile egress entry opens one further https destination and
        injects the credential its URI names, again replacing a placeholder
        the sandbox sent. The runner template already trusts the gateway's
        MITM CA (egress-trust volume, SSL_CERT_FILE in goose).
        """
        header = (
            "metadata:\n"
            f"  atespace: {self.atespace}\n"
            "  name: default\n"
            "rules:\n"
        )
        rules = ""
        for rule in egress:
            rules += "  - https:\n      hostnames:\n"
            rules += "".join(f"        - {host}\n" for host in rule.hostnames)
            rules += (
                "      effects:\n"
                "        replaceHeaders:\n"
                f"          - header: {rule.header}\n"
                f"            prefix: '{rule.prefix}'\n"
                f"            credentialUri: {rule.credential_uri}\n"
            )
        if not self.model_tls:
            return header + (
                "  - http:\n"
                "      hostnames:\n"
                f"        - {self.model_host}\n"
                "      ports:\n"
                "        numbers:\n"
                f"          - {self.model_port}\n"
                "      effects:\n"
                "        replaceHeaders:\n"
                f"          - header: {ACTOR_JWT_HEADER}\n"
                "            actorJwt:\n"
                "              audiences:\n"
                f"                - {ACTOR_JWT_AUDIENCE}\n"
                f"              expirationSeconds: {ACTOR_JWT_SECONDS}\n"
            ) + rules
        return header + (
            "  - https:\n"
            "      hostnames:\n"
            f"        - {self.model_host}\n"
            "      effects:\n"
            "        replaceHeaders:\n"
            "          - header: Authorization\n"
            "            prefix: 'Bearer '\n"
            f"            credentialUri: {self.credential_uri}\n"
        ) + rules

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
            terminate(proc)
            self._release_port(port)
            raise RuntimeError("runner proxy did not become ready")

        def close() -> None:
            terminate(proc)
            self._release_port(port)

        return RunnerEndpoint(base_url=f"http://127.0.0.1:{port}", _close=close)

    def _allocate_port(self) -> int:
        with self._port_lock:
            while True:
                port = free_port()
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
