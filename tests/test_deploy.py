"""Deployment consistency checks; no cluster required."""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _load_all(path: Path):
    return list(yaml.safe_load_all(path.read_text(encoding="utf-8")))


def test_configmap_runner_matches_actor_template():
    config = _load(ROOT / "deploy/core/42-configmap.yaml")["data"]
    template = _load(ROOT / "deploy/substrate/20-runner-template.yaml")

    assert config["NESTLING_RUNNER_TEMPLATE"] == template["metadata"]["name"]
    assert config["NESTLING_RUNNER_IMAGE"] == template["containers"][0]["image"]
    assert "@sha256:" in config["NESTLING_RUNNER_IMAGE"]


def test_configmap_profiles_match_both_actor_templates():
    config = _load(ROOT / "deploy/core/42-configmap.yaml")["data"]
    profiles = {
        item["id"]: item
        for item in json.loads(config["NESTLING_RUNNER_PROFILES"])
    }
    standard = _load(ROOT / "deploy/substrate/20-runner-template.yaml")
    rea = _load(ROOT / "deploy/substrate/20-runner-template.rea.yaml")

    assert profiles["standard"]["template"] == standard["metadata"]["name"]
    assert profiles["standard"]["image"] == standard["containers"][0]["image"]
    assert profiles["rea"]["template"] == rea["metadata"]["name"]
    assert profiles["rea"]["image"] == rea["containers"][0]["image"]
    assert config["NESTLING_DEFAULT_RUNNER_PROFILE"] == "standard"
    assert "@sha256:" in profiles["rea"]["image"]


def test_rea_worker_pool_matches_rea_template_selector():
    pool = _load(ROOT / "deploy/substrate/11-worker-pool-rea.yaml")
    template = _load(ROOT / "deploy/substrate/20-runner-template.rea.yaml")

    assert pool["metadata"]["name"] == "nestling-runner-rea"
    assert template["workerSelector"]["matchLabels"]["workload"] == "nestling-runner-rea"
    assert pool["spec"]["template"]["resources"]["limits"]["memory"] == "5Gi"


def test_app_image_is_digest_pinned():
    documents = _load_all(ROOT / "deploy/core/44-app.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
    assert "@sha256:" in image


def test_observability_is_one_digest_pinned_lgtm_pod():
    documents = _load_all(ROOT / "deploy/observability/10-lgtm.yaml")
    deployments = [doc for doc in documents if doc.get("kind") == "Deployment"]
    assert [item["metadata"]["name"] for item in deployments] == ["otel-lgtm"]

    image = deployments[0]["spec"]["template"]["spec"]["containers"][0]["image"]
    assert "@sha256:" in image

    volumes = deployments[0]["spec"]["template"]["spec"]["volumes"]
    assert any(
        volume.get("persistentVolumeClaim", {}).get("claimName") == "lgtm-data"
        for volume in volumes
    )
    pvc = next(doc for doc in documents if doc.get("kind") == "PersistentVolumeClaim")
    assert pvc["spec"]["resources"]["requests"]["storage"] == "10Gi"

    services = {doc["metadata"]["name"] for doc in documents if doc.get("kind") == "Service"}
    assert {"otel-lgtm", "grafana", "loki", "tempo", "prometheus"} <= services


def test_prometheus_scrapes_gateway_collector_and_pods():
    config = _load(ROOT / "deploy/observability/prometheus.yml")
    jobs = {job["job_name"] for job in config["scrape_configs"]}
    assert jobs == {"agentgateway-proxy", "kubernetes-pods", "otel-collector-self"}
