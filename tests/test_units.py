"""Pure unit tests: validation, state machine, naming rules."""

import subprocess
import sys
from pathlib import Path

import pytest

from nestling import config
from nestling.config import Config, RunnerProfile, _validate
from nestling.db import can_transition
from nestling.substrate import KubectlAteAdapter
from nestling.validation import runner_input_name, safe_display_name


def test_state_machine_allows_only_forward_paths():
    assert can_transition("queued", "starting")
    assert can_transition("queued", "failed")
    assert can_transition("queued", "cancelled")
    assert can_transition("starting", "running")
    assert can_transition("running", "publishing")
    assert can_transition("publishing", "succeeded")
    assert can_transition("running", "failed")
    assert not can_transition("succeeded", "running")
    assert not can_transition("queued", "running")
    assert not can_transition("cancelled", "starting")


def test_safe_display_name_strips_paths_and_control_chars():
    assert safe_display_name("../../etc/passwd") == "passwd"
    assert safe_display_name("a/b\\c.txt") == "c.txt"
    assert safe_display_name("bad\x00name") == "bad_name"
    assert safe_display_name("") == "upload"
    assert len(safe_display_name("x" * 400)) == 255


def test_runner_input_name_is_deterministic_and_safe():
    artifact = {"id": "12345678-0000-0000-0000-000000000000", "original_name": "Notes.TXT"}
    assert runner_input_name(artifact) == "input-12345678.txt"
    artifact["original_name"] = "ohne-endung"
    assert runner_input_name(artifact) == "input-12345678"


def _config(**overrides):
    base = dict(
        postgres_url="postgresql://x",
        dbos_system_database_url="postgresql://x",
        s3_endpoint="http://x",
        s3_bucket="b",
        s3_region="r",
        s3_access_key="a",
        s3_secret_key="s",
        atespace="nestling",
        runner_template="t",
        runner_image="i",
        kubectl_ate="kubectl-ate",
        kubeconfig="",
        substrate_namespace="ate-system",
        proxy_port_range=(1, 2),
        model_base_url="https://openrouter.ai/api/v1",
        model_id="m",
        model_credential_uri="ate-secret://k8s.io/default/ns1/example-api/token",
        loki_url="",
        job_timeout_seconds=900,
        max_input_files=10,
        max_input_file_bytes=10,
        max_input_total_bytes=100,
        max_output_files=10,
        max_output_file_bytes=10,
        cleanup_interval_seconds=60,
    )
    base.update(overrides)
    return Config(**base)


def test_model_endpoint_parsing():
    cfg = _config(model_base_url="https://openrouter.ai/api/v1")
    assert cfg.model_host == "openrouter.ai"
    assert cfg.model_port == 443
    assert cfg.model_tls is True

    cfg = _config(
        model_base_url="http://agentgateway-proxy.agentgateway-system.svc.cluster.local/v1"
    )
    assert cfg.model_host == "agentgateway-proxy.agentgateway-system.svc.cluster.local"
    assert cfg.model_port == 80
    assert cfg.model_tls is False

    with pytest.raises(ValueError):
        _config(model_base_url="ftp://insecure.example").model_host


def test_egress_policy_without_credential_for_plain_http():
    adapter = KubectlAteAdapter(
        kubectl_ate="kubectl-ate",
        atespace="nestling",
        template="t",
        model_host="agentgateway-proxy.agentgateway-system.svc.cluster.local",
        model_port=80,
        model_tls=False,
    )
    policy = adapter._egress_policy()
    assert "- http:" in policy
    assert "- agentgateway-proxy.agentgateway-system.svc.cluster.local" in policy
    assert "- 80" in policy
    assert "actorJwt" in policy
    assert "agentgateway" in policy
    assert "expirationSeconds: 900" in policy
    assert "credentialUri" not in policy
    adapter.close()


def test_egress_policy_injects_credential_over_https():
    adapter = KubectlAteAdapter(
        kubectl_ate="kubectl-ate",
        atespace="nestling",
        template="t",
        model_host="openrouter.ai",
        model_port=443,
        model_tls=True,
        credential_uri="ate-secret://k8s.io/default/nestling/openrouter-api-key/api-key",
    )
    policy = adapter._egress_policy()
    assert "- https:" in policy
    assert "replaceHeaders" in policy
    assert "ate-secret://k8s.io/default/nestling/openrouter-api-key/api-key" in policy
    adapter.close()


def test_egress_policy_keeps_http_rule_with_profile_egress():
    from nestling.config import EgressRule

    adapter = KubectlAteAdapter(
        kubectl_ate="kubectl-ate",
        atespace="nestling",
        template="t",
        model_host="gateway.example",
        model_port=80,
        model_tls=False,
    )
    egress = (
        EgressRule(
            hostnames=("gitlab.com", "api.github.com"),
            header="Authorization",
            prefix="Bearer ",
            credential_uri="ate-secret://bao/kv/gitlab/ci-token/token",
        ),
    )
    policy = adapter._egress_policy(egress)
    # The model rule stays exactly as without egress entries.
    assert "- http:" in policy
    assert "actorJwt" in policy
    # The profile rule renders after it, with every hostname and the URI.
    assert policy.count("- https:") == 1
    assert "- gitlab.com" in policy
    assert "- api.github.com" in policy
    assert "header: Authorization" in policy
    assert "prefix: 'Bearer '" in policy
    assert "ate-secret://bao/kv/gitlab/ci-token/token" in policy
    adapter.close()


def test_egress_policy_without_rules_is_unchanged():
    adapter = KubectlAteAdapter(
        kubectl_ate="kubectl-ate",
        atespace="nestling",
        template="t",
        model_host="gateway.example",
        model_port=80,
        model_tls=False,
    )
    assert adapter._egress_policy() == adapter._egress_policy(egress=())
    adapter.close()


def test_runner_profile_egress_is_parsed_and_validated():
    import json
    import os

    payload = [
        {
            "id": "rea",
            "label": "REA",
            "template": "nestling-runner-rea",
            "image": "localhost:5001/runner@sha256:abc",
            "egress": [
                {
                    "hostnames": ["gitlab.com", "codeload.github.com"],
                    "header": "Authorization",
                    "prefix": "Bearer ",
                    "credentialUri": "ate-secret://bao/kv/gitlab/ci-token/token",
                }
            ],
        }
    ]
    os.environ["NESTLING_RUNNER_PROFILES"] = json.dumps(payload)
    profiles = config._runner_profiles()
    assert profiles[0].egress[0].hostnames == ("gitlab.com", "codeload.github.com")
    assert profiles[0].egress[0].credential_uri == "ate-secret://bao/kv/gitlab/ci-token/token"

    for bad in (
        {"hostnames": [], "header": "Authorization", "credentialUri": "ate-secret://bao/kv/a/b"},
        {"hostnames": ["git lab.com"], "header": "Authorization", "credentialUri": "ate-secret://bao/kv/a/b"},
        # A bare string would iterate into single-character hostnames.
        {"hostnames": "gitlab.com", "header": "Authorization", "credentialUri": "ate-secret://bao/kv/a/b"},
        {"hostnames": ["gitlab.com"], "header": "", "credentialUri": "ate-secret://bao/kv/a/b"},
        # YAML-special values must fail here, not truncate the policy later.
        {"hostnames": ["gitlab.com"], "header": "Authorization #x", "credentialUri": "ate-secret://bao/kv/a/b"},
        {"hostnames": ["gitlab.com"], "header": "Bad\nHeader", "credentialUri": "ate-secret://bao/kv/a/b"},
        {"hostnames": ["gitlab.com"], "header": "Authorization", "prefix": "it's"},
        {"hostnames": ["gitlab.com"], "header": "Authorization", "credentialUri": "k8s-secret://x"},
        {"hostnames": ["gitlab.com"], "header": "Authorization", "credentialUri": "ate-secret://bao/kv/a b"},
        {"hostnames": ["gitlab.com"], "header": "Authorization", "credentialUri": "ate-secret://bao/kv/a#b"},
    ):
        payload[0]["egress"] = [bad]
        os.environ["NESTLING_RUNNER_PROFILES"] = json.dumps(payload)
        with pytest.raises(ValueError, match="egress"):
            config._runner_profiles()


def test_config_repr_hides_secrets():
    cfg = _config(s3_secret_key="supersecret")
    assert "supersecret" not in repr(cfg)


def test_cleanup_interval_must_be_positive():
    with pytest.raises(ValueError, match="NESTLING_CLEANUP_INTERVAL_SECONDS"):
        _validate(_config(cleanup_interval_seconds=0))


def test_egress_policy_file_is_removed_after_creation(monkeypatch):
    adapter = KubectlAteAdapter(
        kubectl_ate="kubectl-ate",
        atespace="nestling",
        template="t",
        model_host="gateway.example",
        model_port=80,
        model_tls=False,
    )
    seen = {}

    def run(args, timeout=120):
        path = Path(args[args.index("-f") + 1])
        seen["path"] = path
        seen["during"] = path.exists()
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(adapter, "_run", run)
    try:
        adapter.apply_egress_policy("job-1")
        assert seen["during"] is True
        assert not seen["path"].exists()
    finally:
        adapter.close()


def test_content_disposition_is_header_safe():
    from nestling.validation import content_disposition

    for name in ('a"b.txt', "x;y.txt", "ümlaut.txt"):
        header = content_disposition(name)
        assert header.startswith('attachment; filename="')
        assert "filename*=UTF-8''" in header
        fallback = header[len('attachment; filename="'):].split('"', 1)[0]
        assert '"' not in fallback
        assert ";" not in fallback


def test_runner_output_names_with_spaces_are_servable(monkeypatch, tmp_path):
    import importlib.util

    monkeypatch.setenv("NESTLING_WORKSPACE", str(tmp_path))
    path = Path(__file__).resolve().parent.parent / "runner" / "runner.py"
    module_name = "nestling_runner_under_test"
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)

        (tmp_path / "output").mkdir(parents=True, exist_ok=True)
        (tmp_path / "output" / "with space.txt").write_text("hello", encoding="utf-8")
        (tmp_path / "stray.txt").write_text("meow", encoding="utf-8")
        (tmp_path / "tmp").mkdir(parents=True, exist_ok=True)
        (tmp_path / "tmp" / "result.json").write_text('{"answer": ""}', encoding="utf-8")

        assert module.safe_name("with space.txt") == "with space.txt"
        assert module.output_path("stray.txt") == str(tmp_path / "stray.txt")
        assert module.output_path("with space.txt") == str(tmp_path / "output" / "with space.txt")
        assert module.RUNNER._collect_outputs() == ""
        assert sorted(o["name"] for o in module.RUNNER.outputs) == [
            "stray.txt",
            "with space.txt",
        ]

        for bad in ("../etc/passwd", "a/b", ""):
            with pytest.raises(ValueError):
                module.safe_name(bad)
    finally:
        sys.modules.pop(module_name, None)


def test_runner_profiles_default_to_the_legacy_single_profile():
    cfg = _config()
    assert [profile.id for profile in cfg.profiles] == ["standard"]
    assert cfg.default_profile.template == "t"


def test_runner_profiles_validate_ids_and_default():
    cfg = _config(
        runner_profiles=(
            RunnerProfile("standard", "Standard", "t", "i"),
            RunnerProfile("rea", "REA", "rea-t", "rea-i"),
        ),
        default_runner_profile="rea",
    )
    _validate(cfg)
    assert cfg.default_profile.id == "rea"
    assert cfg.profile("rea").template == "rea-t"
