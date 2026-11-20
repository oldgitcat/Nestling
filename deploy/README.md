# Deployment

## Layout

```text
deploy/
  core/          Namespace, PostgreSQL, RustFS, ConfigMap, RBAC, App
  substrate/     WorkerPool, ActorTemplate, Egress-Policy-Vorlage (kubectl ate)
  agentgateway/  Gateway, Modell und Tracing (Kustomize)
  observability/ Prometheus, Tempo, Grafana, Dashboards, Loki, Substrate-Overrides
  examples/      Secret-Vorlage ohne echte Werte
```

Manche Ressourcen sind normale Kubernetes-Objekte, andere gehören zur
Substrate-API:

| Ressource | Werkzeug |
|---|---|
| Namespace, Postgres, RustFS, ConfigMap, RBAC, App | `kubectl apply -k deploy/core` |
| WorkerPool | `kubectl apply -f deploy/substrate/10-worker-pool.yaml` |
| ActorTemplate | `kubectl ate create actor-template -f deploy/substrate/20-runner-template.yaml` |
| Egress-Policy | wird pro Job von der App erzeugt; `30-egress-policy.yaml` ist die Vorlage |
| agentgateway | `kubectl apply -k deploy/agentgateway` |
| Observability | `kubectl apply -k deploy/observability` |
| Loki | `kubectl apply -k deploy/observability/loki` |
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
   kubectl ate get actor-template -a nestling   # GOLDEN TAG abwarten
   ```

5. Modell-Proxy:

   ```sh
   printf '%s' '<openrouter-key>' > deploy/agentgateway/openrouter.key
   kubectl apply -k deploy/agentgateway
   ```

6. Observability und Loki:

   ```sh
   kubectl apply -k deploy/observability
   kubectl apply -k deploy/observability/loki
   kubectl apply --server-side --field-manager=nestling-collector-config --force-conflicts \
     -k deploy/observability/substrate/collector
   kubectl apply --server-side --field-manager=nestling-observability --force-conflicts \
     -f deploy/observability/substrate/disable-prometheus.yaml
   ```

7. Grafana-Datasource für Loki ergänzen:

   ```sh
   kubectl -n telemetry patch deployment grafana --type=strategic \
     --patch-file deploy/observability/loki/grafana-deployment-patch.yaml
   ```

Die ausführliche Betriebsanleitung steht in
[`../docs/OPERATIONS.md`](../docs/OPERATIONS.md).

## Rollback

`deploy/substrate/20-runner-template.previous.yaml` enthält das vorherige
Runner-Template. Es wird nicht automatisch angewendet. Für einen Rückwechsel
den Template-Namen in `deploy/core/42-configmap.yaml` und
`NESTLING_RUNNER_TEMPLATE` ändern und die App neu ausrollen.
