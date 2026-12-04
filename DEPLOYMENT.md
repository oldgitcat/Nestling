# Deployment

Die Befehle laufen vom Nestling-Repo-Root in Bash. Vorausgesetzt sind der richtige
`kubectl`-Kontext, [Substrate v1.0.1 mit MicroVM und agentgateway](docs/OPERATIONS.md#voraussetzungen)
und die in den Manifesten referenzierten Images. Ohne Internetzugang siehe
[docs/AIRGAPPED.md](docs/AIRGAPPED.md).

Auf einem frischen Cluster Schritt 3 (eigenes PostgreSQL) **vor** der
Substrate-Installation ausführen: Substrate verbindet sich als externe
Datenbank damit
([Betriebsanleitung, Substrate-Release](docs/OPERATIONS.md#substrate-release)).

## Images bauen

Für einen App-Build muss `bin/kubectl-ate` ein ausführbares **Linux**-Binary
für die Architektur des App-Containers sein. Beispiel für das aktuelle amd64-Image:

```sh
(
  set -e
  mkdir -p bin
  dest="$PWD/bin/kubectl-ate"
  tmp=$(mktemp -d)
  cd "$tmp"
  url=https://github.com/agent-substrate/substrate/releases/download/v1.0.1
  curl -fsSLO "$url/kubectl-ate-linux-amd64"
  curl -fsSLO "$url/kubectl-ate-linux-amd64.sha256"
  sha256sum -c kubectl-ate-linux-amd64.sha256
  install -m 755 kubectl-ate-linux-amd64 "$dest"
  rm kubectl-ate-linux-amd64{,.sha256}
  cd / && rmdir "$tmp"
)

REGISTRY=localhost:5001
TAG=dev
docker build -f docker/app.Dockerfile -t "$REGISTRY/nestling-app:$TAG" .
docker push "$REGISTRY/nestling-app:$TAG"
docker build -f docker/runner.Dockerfile --build-arg GOOSE_VERSION=1.60.2 \
  -t "$REGISTRY/nestling-runner:$TAG" runner/
docker push "$REGISTRY/nestling-runner:$TAG"
```

Optionales REA-Profil (benötigt das REA-Basisimage):

```sh
docker build -f runner/rea.Dockerfile \
  --build-arg REA_BASE_IMAGE=localhost/gaensestall-rea-job:latest \
  --build-arg NESTLING_RUNNER_IMAGE="$REGISTRY/nestling-runner:$TAG" \
  -t "$REGISTRY/nestling-runner-rea:$TAG" runner/
docker push "$REGISTRY/nestling-runner-rea:$TAG"
```

Den beim Push ausgegebenen App-Digest in `deploy/core/44-app.yaml` eintragen.
Bei neuen Runner-Digests zuerst ein neues ActorTemplate anlegen, den Golden Tag
abwarten und dann Template-Namen und Digest in `deploy/core/42-configmap.yaml` umstellen.

## Reihenfolge

1. Namespace anlegen:

   ```sh
   kubectl apply -f deploy/core/00-namespace.yaml
   ```

2. **Secrets und RustFS-Zugang**:

   Auf einer frischen Installation das App-Secret mit DB-Passwörtern und einem
   zufälligen S3-Schlüssel anlegen. Auf einem bestehenden Cluster unverändert
   lassen, aber die zwei Substrate-Schlüssel ergänzen, falls sie noch fehlen
   (sehen in `deploy/examples/secret.example.yaml` nach):

   ```sh
   S3_SECRET_KEY=$(openssl rand -hex 32)
   kubectl -n nestling create secret generic nestling-secrets \
     --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
     --from-literal=SUBSTRATE_DB_OWNER_PASSWORD="$(openssl rand -hex 16)" \
     --from-literal=SUBSTRATE_DB_READWRITE_PASSWORD="$(openssl rand -hex 16)" \
     --from-literal=S3_ACCESS_KEY=nestling-app \
     --from-literal=S3_SECRET_KEY="$S3_SECRET_KEY"
   unset S3_SECRET_KEY
   ```

   Nestling braucht einen eigenen, nur auf den Bucket `nestling` beschränkten
   RustFS-Benutzer. In diesem Substrate-Install ist RustFS-IAM kein
   Kubernetes-Objekt, deshalb wird es einmalig mit der
   [RustFS-CLI `rc`](https://github.com/rustfs/cli/releases) eingerichtet
   (getestet mit v0.1.38). Die Admin-Zugangsdaten sind die des RustFS-Servers
   (kind-Default: `rustfsadmin`/`rustfsadmin`).

   In einem zweiten Terminal den Port weiterleiten:

   ```sh
   kubectl -n ate-system port-forward svc/rustfs 19090:9000
   ```

   Dann im Repo-Root:

   ```sh
   kubectl apply -f deploy/substrate/41-rustfs-nestling.yaml
   S3_ACCESS_KEY=$(kubectl -n nestling get secret nestling-secrets -o jsonpath='{.data.S3_ACCESS_KEY}' | base64 -d)
   S3_SECRET_KEY=$(kubectl -n nestling get secret nestling-secrets -o jsonpath='{.data.S3_SECRET_KEY}' | base64 -d)
   rc alias set nestling-bootstrap http://127.0.0.1:19090   # Admin-Zugangsdaten am Prompt
   rc bucket create --ignore-existing nestling-bootstrap/nestling
   rc admin policy ls nestling-bootstrap | grep -qw nestling-artifacts || \
     rc admin policy create nestling-bootstrap nestling-artifacts deploy/substrate/nestling-artifacts-policy.json
   if rc admin user info nestling-bootstrap "$S3_ACCESS_KEY" >/dev/null 2>&1; then
     rc admin user passwd nestling-bootstrap "$S3_ACCESS_KEY" --password-from-env S3_SECRET_KEY
   else
     rc admin user add nestling-bootstrap "$S3_ACCESS_KEY" "$S3_SECRET_KEY"
   fi
   rc admin policy attach nestling-bootstrap nestling-artifacts --user "$S3_ACCESS_KEY"
   rc alias remove nestling-bootstrap
   unset S3_ACCESS_KEY S3_SECRET_KEY
   ```

   Danach den Port-Forward beenden. Die App prüft beim Start nur, ob der
   Bucket existiert; sie legt weder Buckets an noch darf sie `ate-snapshots`
   lesen. Bei einem RustFS-Wipe dieselben Befehle erneut ausführen.

3. **Eigenes PostgreSQL**:

   Nestling betreibt sein eigenes PostgreSQL in `nestling`
   (`deploy/infra/00-postgres.yaml`); Substrate verbindet sich als externe
   Datenbank und der Installer überspringt sein gebündeltes Dev-PostgreSQL.
   Server und Rollen zuerst anlegen, **danach** Substrate installieren
   ([Betriebsanleitung](docs/OPERATIONS.md#substrate-release)):

   ```sh
   kubectl apply -f deploy/infra/00-postgres.yaml
   kubectl -n nestling rollout status deployment/nestling-postgres

   # Datenbank für Substrates Control-Plane:
   cat deploy/infra/10-postgres-bootstrap.sql | kubectl -n nestling exec -i \
     deploy/nestling-postgres -- psql -U nestling -d postgres -v ON_ERROR_STOP=1

   # Rollen, Schema und Grants – Substrates eigenes setup.sql:
   OWNER_PW=$(kubectl -n nestling get secret nestling-secrets \
     -o jsonpath='{.data.SUBSTRATE_DB_OWNER_PASSWORD}' | base64 -d)
   RW_PW=$(kubectl -n nestling get secret nestling-secrets \
     -o jsonpath='{.data.SUBSTRATE_DB_READWRITE_PASSWORD}' | base64 -d)
   cat substrate/pkg/postgressetup/setup.sql | kubectl -n nestling exec -i \
     deploy/nestling-postgres -- psql -U nestling -d substrate \
     -v ON_ERROR_STOP=1 \
     -v substrate_schema=substrate \
     -v substrate_owner_role=substrate_owner \
     -v substrate_owner_user=substrate_owner_user \
     -v substrate_owner_password="$OWNER_PW" \
     -v substrate_readwrite_role=substrate_readwrite \
     -v substrate_readwrite_user=substrate_readwrite_user \
     -v substrate_readwrite_password="$RW_PW"

   # Bootstrap-Login demotieren, sonst bliebe die App ein Superuser:
   cat deploy/infra/11-postgres-bootstrap.sql | kubectl -n nestling exec -i \
     deploy/nestling-postgres -- psql -U nestling -d postgres -v ON_ERROR_STOP=1
   unset OWNER_PW RW_PW
   ```

   Der Bootstrap läuft einmal pro frischem Volume; ein erneuter Lauf schlägt
   bewusst fehl. Die App-Datenbank `nestling` legt das Deployment automatisch
   an. Bestehende Daten aus Substrates gebündeltem PostgreSQL einmalig
   umziehen (siehe
   [Betriebsanleitung](docs/OPERATIONS.md#postgresql)).

4. Substrate-Ressourcen:

   ```sh
   # Nur bei Erstinstallation:
   kubectl ate create atespace nestling
   kubectl apply -f deploy/substrate/10-worker-pool.yaml
   kubectl ate create actor-template -f deploy/substrate/20-runner-template.yaml
   # Optional: REA-Sandbox
   kubectl apply -f deploy/substrate/11-worker-pool-rea.yaml
   kubectl ate create actor-template -f deploy/substrate/20-runner-template.rea.yaml
   kubectl ate get actor-template -a nestling   # GOLDEN TAG abwarten
   ```

5. Modell-Proxy:

   Auf einem neuen Cluster den öffentlichen JWKS abrufen und **vor** dem
   Anwenden in `deploy/agentgateway/20-tracing.yaml` unter `jwks.inline`
   eintragen. Das Gateway verwendet ihn, um die Actor-JWTs zu prüfen:

   ```sh
   kubectl get --raw '/api/v1/namespaces/ate-system/services/https:idp:https/proxy/openid/v1/jwks'
   ```

   ```sh
   read -rsp 'OpenRouter API key: ' OPENROUTER_API_KEY; echo
   kubectl -n agentgateway-system create secret generic openrouter-api-key \
     --from-literal=api-key="$OPENROUTER_API_KEY" \
     --dry-run=client -o yaml | kubectl apply -f -
   unset OPENROUTER_API_KEY
   kubectl apply -k deploy/agentgateway
   ```

6. Observability:

   ```sh
   kubectl create namespace telemetry --dry-run=client -o yaml | kubectl apply -f -
   kubectl apply -k deploy/observability
   kubectl apply --server-side --field-manager=nestling-jaeger --force-conflicts \
     -k deploy/observability/jaeger
   kubectl apply --server-side --field-manager=nestling-collector-config --force-conflicts \
     -k deploy/observability/substrate/collector
   ```

   Sobald `agentgateway-proxy`, `kubernetes-pods` und `otel-collector-self`
   in **Prometheus → Targets** im Namespace `telemetry` gesund sind, den
   zweiten Prometheus entfernen (auch nach einem Substrate-Reinstall):

   ```sh
   kubectl -n otel-system delete deployment/prometheus service/prometheus --ignore-not-found
   ```

   `deploy/observability` startet **einen** Pod `otel-lgtm` mit Grafana,
   Loki und Prometheus. Tempo, Pyroscope und der Collector des Images sind
   abgeschaltet; Traces liegen ausschließlich in Jaeger (`otel-system`), das
   Grafana als Datenquelle nutzt, und Logs gehen direkt vom
   Substrate-Collector an Loki.

7. App starten und die Verbindung zu PostgreSQL und RustFS prüfen:

   ```sh
   kubectl apply -k deploy/core
   kubectl -n nestling rollout status deployment/nestling-app deployment/nestling-web
   kubectl get --raw '/api/v1/namespaces/nestling/services/http:nestling-app:8080/proxy/readyz'
   ```

   Die GUI läuft über Caddy:

   ```sh
   kubectl -n nestling port-forward svc/nestling-web \
     8080:8080 8081:8081 8082:8082 8083:8083 8084:8084
   ```

   GUIs: Nestling <http://127.0.0.1:8080>, Grafana 8081, Jaeger 8082,
   Prometheus 8083, RustFS-Konsole 8084 (`/rustfs/console/`). Login überall
   `admin`/`admin` (Dev-Zugang); die RustFS-Konsole meldet sich zusätzlich mit
   ihren eigenen RustFS-Zugangsdaten an. Neuen Hash erzeugen und in `deploy/core/47-caddy.yaml`
   eintragen:

   ```sh
   docker run --rm caddy:2.10.2-alpine caddy hash-password --plaintext 'new-password'
   kubectl apply -k deploy/core
   kubectl -n nestling rollout restart deployment/nestling-web
   ```

   Caddy hat die Admin-API deaktiviert und liest die Caddyfile beim Start;
   nach einer Änderung den Pod neu starten. Der direkte App-Service
   `nestling-app` bleibt ohne Login und ist nur für interne Aufrufe gedacht.

Die ausführliche Betriebsanleitung steht in
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Tests und Lint

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt ruff
(
  set -e
  pg=$(docker run -d --rm -p 127.0.0.1::5432 \
    -e POSTGRES_USER=nestling -e POSTGRES_PASSWORD=nestling -e POSTGRES_DB=nestling postgres:18-alpine)
  trap 'docker stop "$pg" >/dev/null' EXIT
  for i in {1..30}; do
    docker exec "$pg" pg_isready -h 127.0.0.1 -U nestling -d nestling >/dev/null && break
    sleep 1
  done
  docker exec "$pg" pg_isready -h 127.0.0.1 -U nestling -d nestling
  NESTLING_TEST_POSTGRES_URL="postgresql://nestling:nestling@$(docker port "$pg" 5432/tcp)/nestling" \
    .venv/bin/python -m pytest -q
)
.venv/bin/python -m ruff check --select I,F nestling runner tests
git diff --check
```

## Rollback

Für einen Runner-Rollback ein verfügbares Image mit Actor-Header und das
zugehörige Template mit Golden Tag wählen, das Profil in
`deploy/core/42-configmap.yaml` anpassen und die App neu ausrollen.
`deploy/substrate/20-runner-template.previous.yaml` ist dafür ungeeignet:
Dieser Runner sendet `X-Nestling-Actor` nicht und bekommt unter `Strict` ein `401`.
