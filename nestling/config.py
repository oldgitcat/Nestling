"""Central configuration. Every environment-dependent value lives here."""

import json
import os
import re
from dataclasses import dataclass, field
from urllib.parse import ParseResult, urlparse


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


@dataclass(frozen=True)
class EgressRule:
    """One external destination a job's egress policy opens, with the
    credential the egress gateway injects into the named header.

    The actor sends the header with a placeholder value; the gateway
    resolves `credential_uri` (an ate-secret:// URI, class "bao" backed by
    OpenBao) and replaces the value out of band. The actor never holds the
    secret.
    """

    hostnames: tuple[str, ...]
    header: str
    prefix: str = ""
    credential_uri: str = ""


@dataclass(frozen=True)
class RunnerProfile:
    """A selectable runner image and its Substrate ActorTemplate."""

    id: str
    label: str
    template: str
    image: str
    description: str = ""
    egress: tuple[EgressRule, ...] = ()


@dataclass(frozen=True)
class Config:
    # PostgreSQL: application metadata and DBOS workflow persistence.
    postgres_url: str
    dbos_system_database_url: str

    # RustFS / S3 for inputs and outputs.
    s3_endpoint: str
    s3_bucket: str
    s3_region: str
    s3_access_key: str = field(repr=False)
    s3_secret_key: str = field(repr=False)

    # Substrate adapter.
    atespace: str
    runner_template: str
    runner_image: str
    kubectl_ate: str
    kubeconfig: str
    substrate_namespace: str
    proxy_port_range: tuple[int, int]

    # Model endpoint. The API key is not part of this configuration: either
    # agentgateway adds it upstream of the model provider, or the egress
    # gateway injects it (for https endpoints, see `model_credential_uri`).
    model_base_url: str
    model_id: str
    model_credential_uri: str

    # Optional Loki endpoint for live job logs. Empty disables the relay.
    loki_url: str

    # Limits.
    job_timeout_seconds: int
    max_input_files: int
    max_input_file_bytes: int
    max_input_total_bytes: int
    max_output_files: int
    max_output_file_bytes: int

    cleanup_interval_seconds: int
    job_retention_days: int = 30
    job_concurrency: int = 2
    runner_profiles: tuple[RunnerProfile, ...] = ()
    default_runner_profile: str = "standard"

    # Browser-facing Grafana links for per-job logs and traces (the trace
    # dashboard reads the trace from Jaeger). Empty hides the corresponding
    # buttons.
    grafana_url: str = "http://127.0.0.1:8081"
    grafana_logs_dashboard: str = "nestling-logs"
    grafana_trace_dashboard: str = "nestling-trace"

    @property
    def profiles(self) -> tuple[RunnerProfile, ...]:
        if self.runner_profiles:
            return self.runner_profiles
        return (
            RunnerProfile(
                id="standard",
                label="Standard",
                template=self.runner_template,
                image=self.runner_image,
                description="Allgemeiner Arbeitsbereich mit Python und Goose.",
            ),
        )

    def profile(self, profile_id: str) -> RunnerProfile | None:
        return next((item for item in self.profiles if item.id == profile_id), None)

    @property
    def default_profile(self) -> RunnerProfile:
        return self.profile(self.default_runner_profile) or self.profiles[0]

    @property
    def _model_url(self) -> ParseResult:
        parsed = urlparse(self.model_base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("NESTLING_MODEL_BASE_URL must be an http(s) URL")
        return parsed

    @property
    def model_host(self) -> str:
        host = self._model_url.hostname
        if not host:
            raise ValueError("NESTLING_MODEL_BASE_URL must be an http(s) URL")
        return host

    @property
    def model_port(self) -> int:
        parsed = self._model_url
        if parsed.port:
            return parsed.port
        return 443 if parsed.scheme == "https" else 80

    @property
    def model_tls(self) -> bool:
        return self._model_url.scheme == "https"


def _egress_rules(index: int, item: dict) -> tuple[EgressRule, ...]:
    raw = item.get("egress", [])
    if raw in (None, "", []):
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"NESTLING_RUNNER_PROFILES[{index}].egress must be a JSON array")
    rules: list[EgressRule] = []
    for entry_index, entry in enumerate(raw):
        where = f"NESTLING_RUNNER_PROFILES[{index}].egress[{entry_index}]"
        if not isinstance(entry, dict):
            raise ValueError(f"{where} must be an object")
        raw_hostnames = entry.get("hostnames", [])
        if not isinstance(raw_hostnames, list):
            raise ValueError(f"{where} hostnames must be a JSON array of names")
        hostnames = tuple(
            str(host).strip().lower() for host in raw_hostnames if str(host).strip()
        )
        header = str(entry.get("header", "")).strip()
        prefix = str(entry.get("prefix", ""))
        credential_uri = str(entry.get("credentialUri", "")).strip()
        if not hostnames:
            raise ValueError(f"{where} needs at least one hostname")
        for host in hostnames:
            if any(char in host for char in "/: "):
                raise ValueError(f"{where} hostname {host!r} must be a bare DNS name")
        # Strict shapes: these values land verbatim in the rendered YAML
        # policy, so anything YAML-special (quotes, #, newlines, spaces)
        # must fail here rather than truncate or break the policy later.
        if not re.fullmatch(r"[A-Za-z0-9-]+", header):
            raise ValueError(f"{where} header must be a plain HTTP header name")
        if "'" in prefix or "\n" in prefix:
            raise ValueError(f"{where} prefix must not contain quotes or newlines")
        if not re.fullmatch(r"ate-secret://[A-Za-z0-9._/-]+", credential_uri):
            raise ValueError(f"{where} credentialUri must be a plain ate-secret:// URI")
        rules.append(
            EgressRule(
                hostnames=hostnames,
                header=header,
                prefix=prefix,
                credential_uri=credential_uri,
            )
        )
    return tuple(rules)


def _runner_profiles() -> tuple[RunnerProfile, ...]:
    raw = _env("NESTLING_RUNNER_PROFILES")
    if not raw.strip():
        return ()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"NESTLING_RUNNER_PROFILES is not valid JSON: {exc}") from exc
    if not isinstance(payload, list):
        raise ValueError("NESTLING_RUNNER_PROFILES must be a JSON array")
    profiles: list[RunnerProfile] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            raise ValueError(f"NESTLING_RUNNER_PROFILES[{index}] must be an object")
        values = {
            key: str(item.get(key, "")).strip()
            for key in ("id", "label", "template", "image", "description")
        }
        missing = [key for key in ("id", "label", "template", "image") if not values[key]]
        if missing:
            raise ValueError(
                f"NESTLING_RUNNER_PROFILES[{index}] is missing {', '.join(missing)}"
            )
        profiles.append(RunnerProfile(**values, egress=_egress_rules(index, item)))
    return tuple(profiles)


def load_config() -> Config:
    postgres = _env("NESTLING_POSTGRES_URL")
    profiles = _runner_profiles()
    default_profile = _env("NESTLING_DEFAULT_RUNNER_PROFILE") or (
        profiles[0].id if profiles else "standard"
    )
    cfg = Config(
        postgres_url=postgres,
        dbos_system_database_url=_env("NESTLING_DBOS_SYSTEM_DATABASE_URL", postgres),
        s3_endpoint=_env("NESTLING_S3_ENDPOINT", "http://localhost:9000"),
        s3_bucket=_env("NESTLING_S3_BUCKET", "nestling"),
        s3_region=_env("NESTLING_S3_REGION", "us-east-1"),
        s3_access_key=_env("NESTLING_S3_ACCESS_KEY"),
        s3_secret_key=_env("NESTLING_S3_SECRET_KEY"),
        atespace=_env("NESTLING_ATESPACE", "nestling"),
        runner_template=_env("NESTLING_RUNNER_TEMPLATE"),
        runner_image=_env("NESTLING_RUNNER_IMAGE"),
        kubectl_ate=_env("NESTLING_KUBECTL_ATE", "kubectl-ate"),
        kubeconfig=_env("NESTLING_KUBECONFIG", ""),
        substrate_namespace=_env("NESTLING_SUBSTRATE_NAMESPACE", "ate-system"),
        proxy_port_range=(_env_int("NESTLING_PROXY_PORT_MIN", 18000), _env_int("NESTLING_PROXY_PORT_MAX", 19000)),
        model_base_url=_env("NESTLING_MODEL_BASE_URL"),
        model_id=_env("NESTLING_MODEL_ID"),
        model_credential_uri=_env("NESTLING_MODEL_CREDENTIAL_URI", ""),
        loki_url=_env("NESTLING_LOKI_URL", ""),
        job_timeout_seconds=_env_int("NESTLING_JOB_TIMEOUT_SECONDS", 900),
        max_input_files=_env_int("NESTLING_MAX_INPUT_FILES", 10),
        max_input_file_bytes=_env_int("NESTLING_MAX_INPUT_FILE_BYTES", 20 * 1024 * 1024),
        max_input_total_bytes=_env_int("NESTLING_MAX_INPUT_TOTAL_BYTES", 50 * 1024 * 1024),
        max_output_files=_env_int("NESTLING_MAX_OUTPUT_FILES", 20),
        max_output_file_bytes=_env_int("NESTLING_MAX_OUTPUT_FILE_BYTES", 20 * 1024 * 1024),
        cleanup_interval_seconds=_env_int("NESTLING_CLEANUP_INTERVAL_SECONDS", 60),
        job_retention_days=_env_int("NESTLING_JOB_RETENTION_DAYS", 30),
        job_concurrency=_env_int("NESTLING_JOB_CONCURRENCY", 2),
        runner_profiles=profiles,
        default_runner_profile=default_profile,
        grafana_url=_env("NESTLING_GRAFANA_URL", "http://127.0.0.1:8081"),
        grafana_logs_dashboard=_env("NESTLING_GRAFANA_LOGS_DASHBOARD", "nestling-logs"),
        grafana_trace_dashboard=_env("NESTLING_GRAFANA_TRACE_DASHBOARD", "nestling-trace"),
    )
    _validate(cfg)
    return cfg


def _validate(cfg: Config) -> None:
    if not cfg.postgres_url:
        raise ValueError("NESTLING_POSTGRES_URL is required")
    if not cfg.s3_access_key or not cfg.s3_secret_key:
        raise ValueError("NESTLING_S3_ACCESS_KEY and NESTLING_S3_SECRET_KEY are required")
    if cfg.job_timeout_seconds < 1:
        raise ValueError("NESTLING_JOB_TIMEOUT_SECONDS must be positive")
    for name, value in (
        ("NESTLING_MAX_INPUT_FILES", cfg.max_input_files),
        ("NESTLING_MAX_INPUT_FILE_BYTES", cfg.max_input_file_bytes),
        ("NESTLING_MAX_INPUT_TOTAL_BYTES", cfg.max_input_total_bytes),
        ("NESTLING_MAX_OUTPUT_FILES", cfg.max_output_files),
        ("NESTLING_MAX_OUTPUT_FILE_BYTES", cfg.max_output_file_bytes),
    ):
        if value < 1:
            raise ValueError(f"{name} must be positive")
    if cfg.max_input_file_bytes > cfg.max_input_total_bytes:
        raise ValueError("per-file limit must not exceed the total input limit")
    profiles = cfg.profiles
    if not profiles:
        raise ValueError("at least one runner profile is required")
    ids = [item.id for item in profiles]
    if len(ids) != len(set(ids)):
        raise ValueError("runner profile ids must be unique")
    for item in profiles:
        if not item.template or not item.image:
            raise ValueError(f"runner profile {item.id!r} needs template and image")
    if cfg.default_runner_profile not in ids:
        raise ValueError(
            f"NESTLING_DEFAULT_RUNNER_PROFILE {cfg.default_runner_profile!r} is not a configured profile"
        )
    if not cfg.model_id:
        raise ValueError("NESTLING_MODEL_ID is required")
    cfg.model_host  # validates the URL scheme early
    if cfg.job_concurrency < 1:
        raise ValueError("NESTLING_JOB_CONCURRENCY must be at least 1")
    if cfg.cleanup_interval_seconds < 1:
        raise ValueError("NESTLING_CLEANUP_INTERVAL_SECONDS must be positive")
    if cfg.job_retention_days < 0:
        raise ValueError("NESTLING_JOB_RETENTION_DAYS must not be negative")
    if cfg.loki_url:
        parsed = urlparse(cfg.loki_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("NESTLING_LOKI_URL must be an http(s) URL")
    if cfg.grafana_url:
        parsed = urlparse(cfg.grafana_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("NESTLING_GRAFANA_URL must be an http(s) URL")
