"""Deployment consistency checks; no cluster required."""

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


def test_app_image_is_digest_pinned():
    documents = _load_all(ROOT / "deploy/core/44-app.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
    assert "@sha256:" in image
