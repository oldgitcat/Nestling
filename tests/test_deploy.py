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
    assert {"grafana", "loki", "prometheus"} <= services
    assert {"tempo", "otel-lgtm"}.isdisjoint(services)


def test_lgtm_does_not_start_tempo():
    documents = _load_all(ROOT / "deploy/observability/10-lgtm.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]

    assert container["command"] == ["/bin/bash", "/otel-lgtm/nestling/run-all.sh"]
    assert "tempo-http" not in {port["name"] for port in container["ports"]}
    assert not any(item["name"].startswith("TEMPO") for item in container["env"])


def test_lgtm_runs_only_grafana_loki_and_prometheus():
    script = (ROOT / "deploy/observability/lgtm/run-all.sh").read_text(encoding="utf-8")
    started = {
        line.split("./", 1)[1]
        for line in script.splitlines()
        if line.startswith("start ./")
    }
    assert started == {"run-grafana.sh", "run-loki.sh", "run-prometheus.sh"}

    documents = _load_all(ROOT / "deploy/observability/10-lgtm.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    ports = {port["name"] for port in container["ports"]}
    assert {"otlp-grpc", "otlp-http", "pyroscope"}.isdisjoint(ports)


def test_grafana_uses_jaeger_for_traces():
    config = _load(ROOT / "deploy/observability/lgtm/grafana-datasources.yaml")
    sources = {item["name"]: item for item in config["datasources"]}

    assert sources["Jaeger"]["uid"] == "jaeger"
    assert "jaeger.otel-system.svc.cluster.local" in sources["Jaeger"]["url"]
    assert "Tempo" not in sources
    assert "Pyroscope" not in sources


def test_jaeger_is_pinned_to_the_v1_query_api():
    documents = _load_all(ROOT / "deploy/observability/jaeger/11-jaeger.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]

    # 2.21 removed the v1 API that Grafana's Jaeger data source still calls.
    assert "jaeger:2.20.0@" in image
    assert "@sha256:" in image


def test_dashboards_have_no_tempo_datasource():
    for path in (ROOT / "deploy/observability/dashboards").glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert '"tempo"' not in text, path.name


def test_collector_sends_logs_directly_to_loki():
    config = _load(ROOT / "deploy/observability/substrate/collector/lgtm.yaml")
    traces = config["service"]["pipelines"].get("traces")
    assert traces is None or "otlp/lgtm" not in traces["exporters"]

    logs = config["service"]["pipelines"]["logs"]["exporters"]
    assert "otlphttp/loki" in logs
    assert "otlp/lgtm" not in logs
    assert "loki.telemetry.svc.cluster.local" in config["exporters"]["otlphttp/loki"]["endpoint"]


def test_app_uses_substrate_rustfs():
    config = _load(ROOT / "deploy/core/42-configmap.yaml")["data"]
    assert "rustfs.ate-system.svc" in config["NESTLING_S3_ENDPOINT"]


def test_gui_is_behind_the_oidc_gate():
    documents = _load_all(ROOT / "deploy/core/47-caddy.yaml")
    config = next(doc for doc in documents if doc.get("kind") == "ConfigMap")
    caddyfile = config["data"]["Caddyfile"]

    # No basic auth remains: the gate is the only browser authentication.
    assert "basic_auth" not in caddyfile
    # One shared snippet guards every listener: the session check turns a
    # 401 into the sign-in redirect, the callback route stays open.
    assert caddyfile.count("forward_auth oauth2-proxy.nestling.svc.cluster.local:4180") == 1
    assert caddyfile.count("uri /oauth2/auth") == 1
    assert caddyfile.count("redir * /oauth2/start?rd={http.request.uri} 302") == 1
    assert caddyfile.count("handle /oauth2/*") == 1
    assert caddyfile.count("import guarded_proxy ") == 5  # every GUI port
    # The in-cluster Keycloak route is optional: an import glob that
    # tolerates the ConfigMap being absent.
    assert "import /etc/caddy/keycloak/*.caddy" in caddyfile
    assert "import guarded_proxy nestling-app:8080" in caddyfile
    assert "respond 200" in caddyfile  # the unauth health probe stays open

    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert "@sha256:" in container["image"]
    assert "NET_BIND_SERVICE" in container["securityContext"]["capabilities"]["add"]

    # The optional Keycloak route mounts with optional: true, so an external
    # Keycloak means simply not applying its ConfigMap.
    volumes = {item["name"]: item for item in deployment["spec"]["template"]["spec"]["volumes"]}
    assert volumes["keycloak-route"]["configMap"]["optional"] is True

    services = {
        doc["metadata"]["name"]: doc
        for doc in documents
        if doc.get("kind") == "Service"
    }
    assert "caddy" in services
    ports = {port["name"]: port["port"] for port in services["caddy"]["spec"]["ports"]}
    expected = {"grafana": 8081, "jaeger": 8082, "prometheus": 8083, "rustfs": 8084}
    assert all(ports.get(name) == port for name, port in expected.items())

    for upstream in (
        "grafana.telemetry.svc.cluster.local:80",
        "jaeger.otel-system.svc.cluster.local:16686",
        "prometheus.telemetry.svc.cluster.local:9090",
        "rustfs.ate-system.svc.cluster.local:9001",
    ):
        assert upstream in caddyfile


def test_netpol_allows_rustfs_console_for_caddy():
    documents = _load_all(ROOT / "deploy/substrate/41-rustfs-nestling.yaml")
    netpol = documents[0]
    rules = netpol["spec"]["ingress"]
    caddy = [
        rule
        for rule in rules
        if {"app": "caddy"}
        in [source.get("podSelector", {}).get("matchLabels", {}) for source in rule["from"]]
    ]
    assert caddy
    assert any(port["port"] == 9001 for rule in caddy for port in rule["ports"])


def test_oauth2_proxy_gate_splits_browser_and_cluster_urls():
    documents = _load_all(ROOT / "deploy/core/48-oauth2-proxy.yaml")
    config = next(doc for doc in documents if doc.get("kind") == "ConfigMap")
    settings = config["data"]

    # The gate only knows URLs: the issuer and login URL face the browser
    # (the port-forward), token and JWKS URLs face the cluster. Swapping in
    # an external Keycloak is editing these values, nothing else.
    assert settings["OAUTH2_PROXY_PROVIDER"] == "keycloak-oidc"
    assert settings["OAUTH2_PROXY_OIDC_ISSUER_URL"].startswith("http://127.0.0.1:8080/auth/realms/")
    assert settings["OAUTH2_PROXY_LOGIN_URL"].startswith("http://127.0.0.1:8080/auth/realms/")
    assert settings["OAUTH2_PROXY_REDEEM_URL"].startswith("http://keycloak.keycloak.svc.cluster.local:8080/auth/realms/")
    assert settings["OAUTH2_PROXY_OIDC_JWKS_URL"].startswith("http://keycloak.keycloak.svc.cluster.local:8080/auth/realms/")
    assert settings["OAUTH2_PROXY_UPSTREAMS"] == "static://200"
    # All GUI ports are valid callback targets; the cookie covers them.
    assert settings["OAUTH2_PROXY_WHITELIST_DOMAINS"] == "127.0.0.1"

    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert "@sha256:" in container["image"]
    sources = [item["secretRef"]["name"] for item in container["envFrom"] if "secretRef" in item]
    assert "oauth2-proxy-secrets" in sources

    # The gate ships with the rest of core: 47-caddy.yaml depends on it.
    kustomization = _load(ROOT / "deploy/core/kustomization.yaml")
    assert "48-oauth2-proxy.yaml" in kustomization["resources"]


def test_keycloak_is_a_separate_swappable_module():
    documents = _load_all(ROOT / "deploy/keycloak/00-keycloak.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item for item in container["env"]}

    assert "@sha256:" in container["image"]
    # The realm and both clients import declaratively; users and further
    # realms live in the database afterwards.
    assert "--import-realm" in container["args"]
    assert env["KC_BOOTSTRAP_ADMIN_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == "keycloak-secrets"
    assert env["KC_DB"]["value"] == "postgres"
    assert env["KC_DB_URL"]["value"].endswith("/keycloak")
    # The management interface lives under the relative path /auth.
    assert deployment["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]["path"] == "/auth/health/ready"

    realm = json.loads(
        next(doc for doc in documents if doc.get("kind") == "ConfigMap")["data"]["nestling-realm.json"]
    )
    client_ids = {client["clientId"] for client in realm["clients"]}
    assert client_ids == {"oauth2-gui", "grafana"}
    redirects = next(c for c in realm["clients"] if c["clientId"] == "oauth2-gui")["redirectUris"]
    assert len(redirects) == 5  # one callback per GUI port

    # The optional Caddy route is its own ConfigMap, applied only with the
    # bundled Keycloak.
    route = _load_all(ROOT / "deploy/keycloak/20-caddy-auth-route.yaml")
    route_body = route[0]["data"]["keycloak-auth.caddy"]
    assert "handle /auth/*" in route_body
    assert "reverse_proxy keycloak.keycloak.svc.cluster.local:8080" in route_body


def test_grafana_speaks_native_oidc_against_keycloak():
    documents = _load_all(ROOT / "deploy/observability/10-lgtm.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    env = {item["name"]: item.get("value", "") for item in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}

    assert env["GF_AUTH_GENERIC_OAUTH_ENABLED"] == "true"
    assert env["GF_AUTH_GENERIC_OAUTH_CLIENT_ID"] == "grafana"
    # The auth URL faces the browser, token and userinfo face the cluster,
    # mirroring the oauth2-proxy split.
    assert env["GF_AUTH_GENERIC_OAUTH_AUTH_URL"].startswith("http://127.0.0.1:8080/auth/realms/")
    assert env["GF_AUTH_GENERIC_OAUTH_TOKEN_URL"].startswith("http://keycloak.keycloak.svc.cluster.local:8080/auth/realms/")
    assert env["GF_SERVER_ROOT_URL"] == "http://127.0.0.1:8081"


def test_rustfs_policy_is_bucket_scoped():
    documents = _load_all(ROOT / "deploy/substrate/42-rustfs-iam.yaml")
    config = next(doc for doc in documents if doc.get("kind") == "ConfigMap")
    policy = json.loads(config["data"]["nestling-artifacts-policy.json"])

    resources = [
        resource
        for statement in policy["Statement"]
        for resource in (
            statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
        )
    ]
    assert resources
    assert all("arn:aws:s3:::nestling" in resource for resource in resources)


def test_jwks_sync_cronjob_keeps_the_inline_snapshot_current():
    documents = _load_all(ROOT / "deploy/agentgateway/30-jwks-sync.yaml")
    cronjob = next(doc for doc in documents if doc.get("kind") == "CronJob")
    container = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]

    assert "@sha256:" in container["image"]
    assert (
        cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["serviceAccountName"]
        == "agentgateway-jwks-sync"
    )

    script = container["args"][0]
    assert "services/https:idp:https/proxy/openid/v1/jwks" in script
    # Fail closed: never write a non-JWKS answer into the policy.
    assert '"keys"' in script
    # Replace exactly the inline leaf, nothing else in the policy.
    assert "providers/0/jwks/inline" in script
    assert "20-tracing.yaml" not in script

    # RBAC is scoped to the one service proxy and the one policy leaf.
    roles = {
        (doc["metadata"]["namespace"], doc["metadata"]["name"]): doc
        for doc in documents
        if doc.get("kind") == "Role"
    }
    ate_role = roles[("ate-system", "agentgateway-jwks-sync")]
    assert ate_role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["services/proxy"],
            "resourceNames": ["https:idp:https"],
            "verbs": ["get"],
        }
    ]
    gw_role = roles[("agentgateway-system", "agentgateway-jwks-sync")]
    assert gw_role["rules"][0]["resourceNames"] == ["tracing"]

    # The sync deploys with the rest of the agentgateway objects.
    kustomization = _load(ROOT / "deploy/agentgateway/kustomization.yaml")
    assert "30-jwks-sync.yaml" in kustomization["resources"]


def test_egress_example_matches_adapter_constants():
    from nestling.substrate import (
        ACTOR_JWT_AUDIENCE,
        ACTOR_JWT_HEADER,
        ACTOR_JWT_SECONDS,
    )

    example = (ROOT / "deploy/substrate/30-egress-policy.example.yaml").read_text(
        encoding="utf-8"
    )
    assert f"- header: {ACTOR_JWT_HEADER}" in example
    assert f"- {ACTOR_JWT_AUDIENCE}" in example
    assert f"expirationSeconds: {ACTOR_JWT_SECONDS}" in example

    tracing = (ROOT / "deploy/agentgateway/20-tracing.yaml").read_text(encoding="utf-8")
    assert f"name: {ACTOR_JWT_HEADER}" in tracing
    assert f"- {ACTOR_JWT_AUDIENCE}" in tracing


def test_openbao_is_persistent_and_self_unsealing():
    documents = _load_all(ROOT / "deploy/bao/00-openbao.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    containers = {
        item["name"]: item for item in deployment["spec"]["template"]["spec"]["containers"]
    }
    assert set(containers) == {"bao", "unseal"}
    for container in containers.values():
        assert "@sha256:" in container["image"]

    # The unseal key is optional at first boot (bootstrap order) and comes
    # from a Secret afterwards, never from the manifest.
    key_ref = containers["unseal"]["env"][1]["valueFrom"]["secretKeyRef"]
    assert key_ref == {"name": "bao-unseal", "key": "key", "optional": True}

    # Raft on the PVC keeps secrets across restarts.
    pvc = next(doc for doc in documents if doc.get("kind") == "PersistentVolumeClaim")
    assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]


def test_openbao_netpol_admits_only_the_credprovider():
    documents = _load_all(ROOT / "deploy/bao/00-openbao.yaml")
    netpol = next(doc for doc in documents if doc.get("kind") == "NetworkPolicy")
    sources = netpol["spec"]["ingress"][0]["from"]
    assert sources == [
        {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "ate-system"}},
            "podSelector": {"matchLabels": {"app": "bao-credprovider"}},
        }
    ]


def test_bao_credprovider_scopes_to_atespace_and_netpol():
    documents = _load_all(ROOT / "deploy/bao/20-credprovider.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item for item in container["env"]}

    assert "@sha256:" in container["image"]
    assert env["BAO_ADDR"]["value"] == "http://bao.bao-system.svc:8200"
    assert env["BAO_ALLOWED_ATESPACE"]["value"] == "nestling"
    assert env["BAO_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "bao-credprovider-token"

    netpol = next(doc for doc in documents if doc.get("kind") == "NetworkPolicy")
    source = netpol["spec"]["ingress"][0]["from"][0]["podSelector"]["matchLabels"]
    assert source == {"app": "atenet-egress"}


def test_install_document_registers_the_bao_provider():
    install = _load(ROOT / "deploy/substrate/install/substrate-install.yaml")
    providers = json.loads(install["atenet"]["egress"]["credentialProvider"])
    names = {item["name"] for item in providers}
    assert names == {"k8s.io", "bao"}
    bao = next(item for item in providers if item["name"] == "bao")
    assert bao["address"] == "bao-credprovider.ate-system.svc:50051"


def test_configmap_profiles_carry_no_egress_by_default():
    # The committed configuration is target-neutral: a profile gains an
    # egress list only when an operator adds one (see DEPLOYMENT.md).
    config = _load(ROOT / "deploy/core/42-configmap.yaml")["data"]
    for item in json.loads(config["NESTLING_RUNNER_PROFILES"]):
        assert "egress" not in item


def test_rustfs_iam_job_provisions_bucket_user_and_policy():
    documents = _load_all(ROOT / "deploy/substrate/42-rustfs-iam.yaml")
    job = next(doc for doc in documents if doc.get("kind") == "Job")
    container = job["spec"]["template"]["spec"]["containers"][0]

    assert "@sha256:" in container["image"]
    # The app's S3 credentials come from the secret, never from the manifest.
    keys = {
        (item["valueFrom"]["secretKeyRef"]["name"], item["valueFrom"]["secretKeyRef"]["key"])
        for item in container["env"]
        if "valueFrom" in item
    }
    assert ("nestling-secrets", "S3_ACCESS_KEY") in keys
    assert ("nestling-secrets", "S3_SECRET_KEY") in keys

    script = container["args"][0]
    assert "rc bucket create --ignore-existing" in script
    assert "rc admin policy create" in script
    assert "rc admin user add" in script
    assert "rc admin policy attach" in script
    # Idempotent: re-running against an existing user updates its password.
    assert "rc admin user passwd" in script


def test_netpol_admits_rustfs_iam_job():
    documents = _load_all(ROOT / "deploy/substrate/41-rustfs-nestling.yaml")
    netpol = documents[0]
    rules = netpol["spec"]["ingress"]
    job = [
        rule
        for rule in rules
        if {"app": "nestling-rustfs-iam"}
        in [source.get("podSelector", {}).get("matchLabels", {}) for source in rule["from"]]
    ]
    assert job
    assert any(port["port"] == 9000 for rule in job for port in rule["ports"])


def test_jaeger_stores_traces_on_a_volume():
    documents = _load_all(ROOT / "deploy/observability/jaeger/11-jaeger.yaml")
    config = next(doc for doc in documents if doc.get("kind") == "ConfigMap")
    jaeger = yaml.safe_load(config["data"]["jaeger.yaml"])
    backend = jaeger["extensions"]["jaeger_storage"]["backends"]["nestling_store"]["badger"]
    assert backend["ephemeral"] is False
    assert backend["ttl"]["spans"] == "336h"

    pvc = next(doc for doc in documents if doc.get("kind") == "PersistentVolumeClaim")
    assert pvc["metadata"]["name"] == "jaeger-data"


def test_app_uses_own_postgres():
    documents = _load_all(ROOT / "deploy/core/44-app.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item.get("value") for item in container["env"]}

    assert "nestling-postgres.nestling.svc" in env["NESTLING_POSTGRES_URL"]
    assert "sslmode=require" in env["NESTLING_POSTGRES_URL"]
    # The own server certificate is RSA-signed, so SCRAM channel binding works.
    assert "channel_binding" not in env["NESTLING_POSTGRES_URL"]
    # config.py falls back to NESTLING_POSTGRES_URL when this is unset.
    assert "NESTLING_DBOS_SYSTEM_DATABASE_URL" not in env


def test_own_postgres_hba_restricts_network_logins():
    documents = _load_all(ROOT / "deploy/infra/00-postgres.yaml")
    config = next(doc for doc in documents if doc.get("kind") == "ConfigMap")
    hba = config["data"]["pg_hba.conf"]

    assert "local all all trust" in hba
    assert "hostssl nestling nestling all scram-sha-256" in hba
    assert "hostssl substrate substrate_user all scram-sha-256" in hba
    assert "host all all all reject" in hba


def test_own_postgres_is_digest_pinned_and_serves_tls():
    documents = _load_all(ROOT / "deploy/infra/00-postgres.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    pod = deployment["spec"]["template"]["spec"]

    for container in pod["initContainers"] + pod["containers"]:
        assert "@sha256:" in container["image"]

    args = pod["containers"][0]["args"]
    assert "ssl=on" in args
    assert "hba_file=/etc/postgres-hba/pg_hba.conf" in args


def test_own_postgres_keeps_the_image_bootstrap_superuser():
    documents = _load_all(ROOT / "deploy/infra/00-postgres.yaml")
    deployment = next(doc for doc in documents if doc.get("kind") == "Deployment")
    env = {
        item["name"]: item.get("value")
        for item in deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    }

    # PostgreSQL 18 refuses to demote the bootstrap superuser, so the
    # deployment leaves POSTGRES_USER at the image default `postgres` and
    # keeps no superuser password. The hba gives that login no network path.
    assert env["POSTGRES_HOST_AUTH_METHOD"] == "trust"
    assert "POSTGRES_USER" not in env
    assert "POSTGRES_PASSWORD" not in env


def test_own_postgres_netpol_admits_app_and_ate_api_server():
    documents = _load_all(ROOT / "deploy/infra/00-postgres.yaml")
    netpol = next(doc for doc in documents if doc.get("kind") == "NetworkPolicy")
    assert netpol["spec"]["policyTypes"] == ["Ingress"]

    sources = {
        port["port"]
        for rule in netpol["spec"]["ingress"]
        for source in rule["from"]
        for port in rule["ports"]
    }
    assert sources == {5432}

    labels = [
        sorted(source.get("podSelector", {}).get("matchLabels", {}).items())
        for rule in netpol["spec"]["ingress"]
        for source in rule["from"]
    ]
    assert [("app", "nestling-app")] in labels
    assert [("app", "ate-api-server")] in labels


def test_substrate_install_document_has_no_credentials():
    install = _load(ROOT / "deploy/substrate/install/substrate-install.yaml")

    assert install["kind"] == "SubstrateInstall"
    assert install["kindCluster"]["enabled"] is True
    assert install["images"]["repo"] == "ghcr.io/agent-substrate/substrate"
    # The document names only what differs from the installer defaults, and
    # connection strings travel through the environment, never the file.
    assert "ateapi" not in install
    # The file channel is string-valued: v1.0.1 rejects lists here.
    assert isinstance(install["ingressAllowedSPIFFEIDs"], str)
    assert install["ingressAllowedSPIFFEIDs"].startswith("spiffe://")


def test_secret_example_carries_substrate_db_login():
    secret = _load(ROOT / "deploy/examples/secret.example.yaml")
    keys = set(secret["stringData"])

    assert {"POSTGRES_PASSWORD", "S3_ACCESS_KEY", "S3_SECRET_KEY"} <= keys
    assert "SUBSTRATE_DB_PASSWORD" in keys
    assert "SUBSTRATE_DB_OWNER_PASSWORD" not in keys


def test_prometheus_scrapes_gateway_collector_and_pods():
    config = _load(ROOT / "deploy/observability/prometheus.yml")
    jobs = {job["job_name"] for job in config["scrape_configs"]}
    assert jobs == {"agentgateway-proxy", "kubernetes-pods", "otel-collector-self"}
