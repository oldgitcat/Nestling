# Deployment

## Layout

> Installation ohne Internetzugang: [docs/AIRGAPPED.md](../docs/AIRGAPPED.md).

```text
deploy/
  core/          Namespace, PostgreSQL, RustFS, ConfigMap, RBAC, App
  substrate/     WorkerPool, ActorTemplate, Egress-Policy-Vorlage (kubectl ate)
  agentgateway/  Gateway, Modell und Tracing (Kustomize)
  observability/ Grafana LGTM, Dashboards, Scrape-Config, Substrate-Overrides
  examples/      Secret-Vorlage ohne echte Werte
```

Manche Ressourcen sind normale Kubernetes-Objekte, andere gehören zur
Substrate-API:

| Ressource | Werkzeug |
|---|---|
| Namespace, Postgres, RustFS, ConfigMap, RBAC, App | `kubectl apply -k deploy/core` |
| WorkerPool (Standard) | `kubectl apply -f deploy/substrate/10-worker-pool.yaml` |
| WorkerPool (REA) | `kubectl apply -f deploy/substrate/11-worker-pool-rea.yaml` |
| ActorTemplate (Standard) | `kubectl ate create actor-template -f deploy/substrate/20-runner-template.yaml` |
| ActorTemplate (REA) | `kubectl ate create actor-template -f deploy/substrate/20-runner-template.rea.yaml` |
| Egress-Policy | wird pro Job von der App erzeugt; `30-egress-policy.yaml` ist die Vorlage |
| agentgateway | `kubectl apply -k deploy/agentgateway` |
| Observability (Grafana LGTM) | `kubectl apply -k deploy/observability` |
| Substrate-Collector-Override | `kubectl apply --server-side ... -k deploy/observability/substrate/collector` |

## Reihenfolge

1. Namespace anlegen:

   ```sh
   kubectl apply -f deploy/core/00-namespace.yaml
   ```

2. Secret anlegen (nie die Beispiel-Datei mit echten Werten committen):

   ```sh
   kubectl -n nestling create secret generic nestling-secrets \
     --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
     --from-literal=S3_ACCESS_KEY=nestling \
     --from-literal=S3_SECRET_KEY="$(openssl rand -hex 16)"
   ```

3. Daten und App:

   ```sh
   kubectl apply -k deploy/core
   kubectl -n nestling rollout status deploy/nestling-app
   ```

4. Substrate-Ressourcen:

   ```sh
   kubectl apply -f deploy/substrate/10-worker-pool.yaml
   kubectl ate create actor-template -f deploy/substrate/20-runner-template.yaml
   # Optional: REA-Sandbox
   kubectl apply -f deploy/substrate/11-worker-pool-rea.yaml
   kubectl ate create actor-template -f deploy/substrate/20-runner-template.rea.yaml
   kubectl ate get actor-template -a nestling   # GOLDEN TAG abwarten
   ```

5. Modell-Proxy:

   ```sh
   read -rsp 'OpenRouter API key: ' OPENROUTER_API_KEY; echo
   kubectl -n agentgateway-system create secret generic openrouter-api-key \
     --from-literal=api-key="$OPENROUTER_API_KEY" \
     --dry-run=client -o yaml | kubectl apply -f -
   unset OPENROUTER_API_KEY
   kubectl apply -k deploy/agentgateway
   ```

   Die Policy `20-tracing.yaml` enthält den öffentlichen JWKS des
   Substrate-IdP als Inline-Snapshot. Auf einem neuen Cluster muss er aus
   `https://idp.ate-system.svc/openid/v1/jwks` aktualisiert werden, sonst
   antwortet agentgateway mit `401`.

6. Observability:

   ```sh
   kubectl apply -k deploy/observability
   kubectl apply --server-side --field-manager=nestling-collector-config --force-conflicts \
     -k deploy/observability/substrate/collector
   kubectl apply --server-side --field-manager=nestling-observability --force-conflicts \
     -f deploy/observability/substrate/disable-prometheus.yaml
   ```

   `deploy/observability` startet **einen** Pod `otel-lgtm` mit Grafana,
   Loki, Tempo, Prometheus und einem OpenTelemetry Collector. Die alten
   Einzel-Deployments und das separate Loki-Kustomize gibt es nicht mehr.

Die ausführliche Betriebsanleitung steht in
[`../docs/OPERATIONS.md`](../docs/OPERATIONS.md).

## Rollback

`deploy/substrate/20-runner-template.previous.yaml` enthält das vorherige
Runner-Template. Es wird nicht automatisch angewendet. Für einen Rückwechsel
den Template-Namen in `deploy/core/42-configmap.yaml` und
`NESTLING_RUNNER_TEMPLATE` ändern und die App neu ausrollen.

Das vorherige Template sendet den `X-Nestling-Actor`-Platzhalter nicht und
bekommt unter der `Strict`-JWT-Policy `401`. Der Betrieb bleibt `Strict`; ein
Rollback braucht ein Runner-Image, das den Actor-Header sendet.
