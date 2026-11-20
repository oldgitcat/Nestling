# Optional Loki for development

Nestling uses Loki in two independent ways:

- **Live job logs:** the app pulls the goose `stream-json` transcript from the
  runner through the existing tunnel and pushes it to Loki. No collector or
  extra sandbox egress is involved. See `docs/OPERATIONS.md`, section
  “Live-Logs in Loki”, and the Grafana dashboard **Nestling Logs**.
- **Pod logs (optional):** the collector override under `collector/` adds
  stdout/stderr from the app, workers and agentgateway proxy.

This standalone Kustomization is not part of `deploy/observability`. It expects
an existing `telemetry` namespace and a default StorageClass (`local-path` in
dev). Render from the repository root without contacting Kubernetes:

```sh
kubectl kustomize deploy/observability/loki
```

Loki runs as a single binary with TSDB schema v13 and filesystem storage. The
standalone `telemetry/loki-data` claim requests 2 GiB and holds the chunks, TSDB
index, and ingester WAL. Ingested logs survive deletion of the emitting actor
and replacement of the Loki pod as long as the claim and its node-local data
remain. **Retention is 7 days** (`limits_config.retention_period: 168h`); the
compactor deletes older blocks from the filesystem store
(`retention_enabled: true`, `delete_request_store: filesystem`). Deletion is
asynchronous (`compaction_interval: 10m`, `retention_delete_delay: 2h`), so the
PVC can briefly hold more than seven days of data. There is no backup; monitor
node disk usage (`local-path` may not enforce the requested size). Deleting the
claim or losing its backing node can result in data loss.

The image tag and multi-platform digest were verified against Docker Hub's
registry manifest metadata without downloading image layers.

## Enable after approving the Loki image

The base observability stack and Substrate collector must already be running.
These manifests are opt-in; applying the base stack does not install Loki.

```sh
kubectl apply -k deploy/observability/loki
kubectl -n telemetry rollout status deployment/loki --timeout=120s
kubectl apply --server-side --field-manager=nestling-collector-config --force-conflicts \
  -k deploy/observability/loki/collector
kubectl -n otel-system rollout status deployment/opentelemetry-collector --timeout=120s
kubectl -n telemetry patch deployment grafana --type=strategic \
  --patch-file deploy/observability/loki/grafana-deployment-patch.yaml
kubectl -n telemetry rollout status deployment/grafana --timeout=120s
```

- **Collector:** The existing OTLP actor-event pipeline is extended, without
  changing the lifecycle counters. The read-only node-log mount adds new
  stdout/stderr from the Nestling app, workers and agentgateway proxy on the
  single kind node. Previously rotated logs are not imported. When kind
  emits an event to both OTLP and a collected stdout stream, both copies can
  appear. This does not change actor network permissions.
- **Grafana:** The patch adds the provisioned `Loki` datasource without
  replacing Prometheus or Tempo. This rolls the Grafana pod; settings that
  only exist in its `emptyDir` are lost, and a local port-forward must be
  re-established. Reapply the patch if a later base deployment replaces the
  datasource volume configuration. In **Explore → Loki**, try
  `{k8s_namespace_name="nestling"}` for new app and worker logs.

Loki has no external exposure or authentication; pods that can reach its
ClusterIP can read and write logs. Logs can contain sensitive workload
output. Use only in a trusted development cluster.
