"""Central configuration. Every environment-dependent value lives here."""

import os
from dataclasses import dataclass, field
from urllib.parse import ParseResult, urlparse


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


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

    # Browser-facing Grafana link for per-job logs. Empty hides the buttons.
    grafana_url: str = "http://127.0.0.1:3000"
    grafana_logs_dashboard: str = "nestling-logs"
    jaeger_url: str = "http://127.0.0.1:16686"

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


def load_config() -> Config:
    postgres = _env("NESTLING_POSTGRES_URL")
    cfg = Config(
        postgres_url=postgres,
        dbos_system_database_url=_env("NESTLING_DBOS_SYSTEM_DATABASE_URL", postgres),
        s3_endpoint=_env("NESTLING_S3_ENDPOINT", "http://localhost:9000"),
        s3_bucket=_env("NESTLING_S3_BUCKET", "nestling"),
        s3_region=_env("NESTLING_S3_REGION", "us-east-1"),
        s3_access_key=_env("NESTLING_S3_ACCESS_KEY"),
        s3_secret_key=_env("NESTLING_S3_SECRET_KEY"),
        atespace=_env("NESTLING_ATESPACE", "nestling"),
        runner_template=_env("NESTLING_RUNNER_TEMPLATE", "nestling-runner"),
        runner_image=_env(
            "NESTLING_RUNNER_IMAGE",
            "localhost:5001/nestling-runner@sha256:a1f3cc0d473c0d42b492fcc2438584f9a8f08fcb1a02d7daf04c8c85424a5008",
        ),
        kubectl_ate=_env("NESTLING_KUBECTL_ATE", "kubectl-ate"),
        kubeconfig=_env("NESTLING_KUBECONFIG", ""),
        substrate_namespace=_env("NESTLING_SUBSTRATE_NAMESPACE", "ate-system"),
        proxy_port_range=(_env_int("NESTLING_PROXY_PORT_MIN", 18000), _env_int("NESTLING_PROXY_PORT_MAX", 19000)),
        model_base_url=_env("NESTLING_MODEL_BASE_URL", "https://openrouter.ai/api/v1"),
        model_id=_env("NESTLING_MODEL_ID", "google/gemini-2.5-flash-lite"),
        model_credential_uri=_env(
            "NESTLING_MODEL_CREDENTIAL_URI",
            "ate-secret://k8s.io/default/nestling/openrouter-api-key/api-key",
        ),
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
        grafana_url=_env("NESTLING_GRAFANA_URL", "http://127.0.0.1:3000"),
        grafana_logs_dashboard=_env("NESTLING_GRAFANA_LOGS_DASHBOARD", "nestling-logs"),
        jaeger_url=_env("NESTLING_JAEGER_URL", "http://127.0.0.1:16686"),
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
    if cfg.jaeger_url:
        parsed = urlparse(cfg.jaeger_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("NESTLING_JAEGER_URL must be an http(s) URL")
