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
   lassen, aber den Substrate-Schlüssel ergänzen, falls er noch fehlt
   (sehen in `deploy/examples/secret.example.yaml` nach):

   ```sh
   S3_SECRET_KEY=$(openssl rand -hex 32)
   kubectl -n nestling create secret generic nestling-secrets \
     --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
     --from-literal=SUBSTRATE_DB_PASSWORD="$(openssl rand -hex 16)" \
     --from-literal=S3_ACCESS_KEY=nestling-app \
     --from-literal=S3_SECRET_KEY="$S3_SECRET_KEY"
   unset S3_SECRET_KEY
   ```

   Nestling braucht einen eigenen, nur auf den Bucket `nestling` beschränkten
   RustFS-Benutzer. RustFS-IAM ist kein Kubernetes-Objekt, aber die
   Provisionierung läuft deklarativ als Job (Bucket, Policy, Benutzer und
   Attachment in `deploy/substrate/42-rustfs-iam.yaml`). RustFS bleibt
   Substrates Instanz in `ate-system`; es gibt keine zweite:

   ```sh
   kubectl apply -f deploy/substrate/41-rustfs-nestling.yaml
   kubectl -n nestling delete job nestling-rustfs-iam --ignore-not-found
   kubectl apply -f deploy/substrate/42-rustfs-iam.yaml
   kubectl -n nestling wait --for=condition=complete job/nestling-rustfs-iam \
     --timeout=180s
   ```

   Der Job ist idempotent und wartet selbst auf RustFS; nach einem
   RustFS-Wipe oder Substrate-Reinstall einfach erneut anwerfen. Die App
   prüft beim Start nur, ob der Bucket existiert; sie legt weder Buckets an
   noch darf sie `ate-snapshots` lesen.

3. **Eigenes PostgreSQL**:

   Nestling betreibt sein eigenes PostgreSQL in `nestling`
   (`deploy/infra/00-postgres.yaml`); Substrate verbindet sich als externe
   Datenbank und der Installer überspringt sein gebündeltes Dev-PostgreSQL.
   Server und Rollen zuerst anlegen, **danach** Substrate installieren
   ([Betriebsanleitung](docs/OPERATIONS.md#substrate-release)):

   ```sh
   kubectl apply -f deploy/infra/00-postgres.yaml
   kubectl -n nestling rollout status deployment/nestling-postgres

   # App-Login, App-Datenbank und Substrate-Datenbank:
   PW=$(kubectl -n nestling get secret nestling-secrets \
     -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)
   cat deploy/infra/10-postgres-bootstrap.sql | kubectl -n nestling exec -i \
     deploy/nestling-postgres -- psql -U postgres -d postgres \
     -v ON_ERROR_STOP=1 -v pw="$PW"

   # Rollen, Schema und Grants – Substrates eigenes setup.sql, in einer
   # Transaktion (dessen set_config ist transaktionslokal; genauso führt es
   # der Installer aus). Ein Login (substrate_user) ist Mitglied beider
   # Rollen; das ist der von Substrate vorgesehene einfache Modus, der
   # Owner-Pool nutzt dieselbe Connection:
   SUBPW=$(kubectl -n nestling get secret nestling-secrets \
     -o jsonpath='{.data.SUBSTRATE_DB_PASSWORD}' | base64 -d)
   { echo 'BEGIN;'; cat substrate/pkg/postgressetup/setup.sql; echo 'COMMIT;'; } | \
     kubectl -n nestling exec -i \
     deploy/nestling-postgres -- psql -U postgres -d substrate \
     -v ON_ERROR_STOP=1 \
     -v substrate_schema=substrate \
     -v substrate_owner_role=substrate_owner \
     -v substrate_owner_user=substrate_user \
     -v substrate_owner_password="$SUBPW" \
     -v substrate_readwrite_role=substrate_readwrite \
     -v substrate_readwrite_user=substrate_user \
     -v substrate_readwrite_password="$SUBPW"

   unset PW SUBPW
   ```

   Der Bootstrap ist idempotent und kann jederzeit erneut laufen, etwa für
   eine Passwort-Rotation. Beide Schritte nutzen den lokalen Socket im Pod;
   der Superuser `postgres` hat laut `pg_hba.conf` keinen Netzwerkzugang.
   Bestehende Daten aus Substrates gebündeltem PostgreSQL einmalig umziehen
   (siehe [Betriebsanleitung](docs/OPERATIONS.md#postgresql)).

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

   `deploy/agentgateway/20-tracing.yaml` prüft Actor-JWTs gegen einen
   Inline-JWKS des Substrate-IdP. Der eingefrorene Snapshot passt zum
   dokumentierten Beispiel-Cluster; der CronJob `agentgateway-jwks-sync`
   (`deploy/agentgateway/30-jwks-sync.yaml`) hält das Feld auf jedem anderen
   Cluster oder nach einer Schlüssel-Rotation aktuell. Nach dem Anwenden
   einmal sofort auslösen:

   ```sh
   kubectl -n agentgateway-system delete job jwks-sync-initial --ignore-not-found
   kubectl -n agentgateway-system create job --from=cronjob/agentgateway-jwks-sync \
     jwks-sync-initial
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
   kubectl -n nestling rollout status deployment/nestling-app deployment/caddy
   kubectl get --raw '/api/v1/namespaces/nestling/services/http:nestling-app:8080/proxy/readyz'
   ```

   Die GUI läuft über Caddy hinter dem OIDC-Gate. Das Gate ist Teil von
   `deploy/core`: **vor** der ersten GUI-Nutzung einmal die Sektion
   [Single Sign-On mit Keycloak](#single-sign-on-mit-keycloak)
   durchlaufen, sonst antworten die GUI-Routen mit 502 (Caddy verweist auf
   den noch nicht eingerichteten Gate):

   ```sh
   kubectl -n nestling port-forward svc/caddy \
     8080:8080 8081:8081 8082:8082 8083:8083 8084:8084
   ```

   GUIs: Nestling <http://127.0.0.1:8080>, Grafana 8081, Jaeger 8082,
   Prometheus 8083, RustFS-Konsole 8084 (`/rustfs/console/`). Der erste
   Aufruf leitet auf den Keycloak-Login um; eine Session gilt für alle
   Ports, Grafana meldet sich automatisch mit dem Keycloak-User an.
   Skripte umgehen das Gate über den direkten App-Service
   (s. [Betriebsanleitung](docs/OPERATIONS.md#abbruch-timeout-diagnose)):

   ```sh
   kubectl -n nestling port-forward svc/nestling-app 8090:8080
   curl http://127.0.0.1:8090/readyz
   ```

   Caddy hat die Admin-API deaktiviert und liest die Caddyfile beim Start;
   nach einer Änderung den Pod neu starten. Der direkte App-Service
   `nestling-app` bleibt ohne Login und ist nur für interne Aufrufe gedacht.

Die ausführliche Betriebsanleitung steht in
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Optional: OpenBao (Credential-Injection)

Profile können Jobs Credentials für externe Services mitgeben, ohne dass
die Sandbox sie je sieht: die Job-Egress-Policy nennt einen
`ate-secret://bao/...`-Pfad, das Egress-Gateway holt den Wert über
`bao-credprovider` aus OpenBao und setzt ihn in den Header, den der Runner
als Platzhalter gesendet hat. Die committete Konfiguration enthält bewusst
**kein** Ziel – jedes Profil bekommt seine `egress`-Einträge erst, wenn du
sie brauchst. So sieht die Form aus (Beliebig viele Ziele pro Profil,
jeder kv-Pfad, z. B. GitLab, Harbor, Nexus, …):

```json
{
  "id": "rea",
  "label": "Reverse Engineering (REA)",
  "template": "nestling-runner-rea",
  "image": "…@sha256:…",
  "egress": [
    {
      "hostnames": ["gitlab.com"],
      "header": "Authorization",
      "prefix": "Bearer ",
      "credentialUri": "ate-secret://bao/kv/gitlab/ci-token/token"
    }
  ]
}
```

```sh
# 1. OpenBao: persistent (Raft auf PVC), Sidecar unsealt nach Restarts.
kubectl apply -f deploy/bao/00-openbao.yaml
kubectl -n bao-system rollout status deploy/bao   # bleibt NotReady bis unsealed

# 2. Einmalig initialisieren (alles via kubectl exec, kein lokales bao nötig):
INIT=$(kubectl -n bao-system exec deploy/bao -c bao -- \
  bao operator init -key-shares=1 -key-threshold=1 -format=json)
echo "$INIT" | python3 -c 'import json,sys; d=json.load(sys.stdin); print("unseal:", d["unseal_keys_b64"][0]); print("root:", d["root_token"])'
kubectl -n bao-system create secret generic bao-unseal --from-literal=key=<UNSEAL_KEY>
kubectl -n bao-system create secret generic bao-root --from-literal=token=<ROOT_TOKEN>
# bao-root ist die Ablage für die spätere Administration (Token setzen,
# rotieren, revokieren — holen via
#   kubectl -n bao-system get secret bao-root -o jsonpath='{.data.token}' | base64 -d
# ); kein laufender Prozess liest es. Wer den Root-Token ganz loswerden
# will, löscht das Secret und revokiert den Token.
kubectl -n bao-system rollout restart deployment/bao
kubectl -n bao-system rollout status deployment/bao   # jetzt Ready

# 3. kv-v2 und einen read-only Token für den Provider anlegen:
ROOT=<ROOT_TOKEN>
kubectl -n bao-system exec deploy/bao -c bao -- env BAO_TOKEN="$ROOT" -- \
  bao secrets enable -path=kv kv-v2
kubectl -n bao-system exec -i deploy/bao -c bao -- env BAO_TOKEN="$ROOT" -- \
  bao policy write read-kv - <<'EOF'
path "kv/data/*" { capabilities = ["read"] }
EOF
BAOTOKEN=$(kubectl -n bao-system exec deploy/bao -c bao -- env BAO_TOKEN="$ROOT" -- \
  bao token create -policy=read-kv -field=token)
kubectl -n ate-system create secret generic bao-credprovider-token \
  --from-literal=token="$BAOTOKEN"

# 4. Provider bauen, deployen und registrieren:
docker build -f docker/credprovider.Dockerfile -t localhost:5001/bao-credprovider:dev .
docker push localhost:5001/bao-credprovider:dev
# Push-Digest in deploy/bao/20-credprovider.yaml eintragen, dann:
kubectl apply -f deploy/bao/20-credprovider.yaml

# 5. Beim Substrate-Install ist der Provider registriert
#    (deploy/substrate/install/substrate-install.yaml, Klasse "bao"); einmal
#    den bekannten Install-Befehl erneut ausführen:
#      cd substrate && go run ./cmd/ate-setup deploy ate-system --config ../deploy/substrate/install/substrate-install.yaml
#    (mit dem Connection-String aus der Betriebsanleitung)

# 6. Ein Secret setzen (Beispiel; Rotation ist derselbe Befehl):
kubectl -n bao-system exec deploy/bao -c bao -- env BAO_TOKEN="$ROOT" -- \
  bao kv put -mount=kv gitlab/ci-token token=<GITLAB_TOKEN>
```

Der Root-Token ist nur Bootstrap-Material; er kann danach revokiert
werden. Details zum Betrieb (Restart-Verhalten, Rotation, Upgrade-Pfade)
stehen in der [Betriebsanleitung](docs/OPERATIONS.md#openbao-credential-injection).

## Single Sign-On mit Keycloak

Alle GUIs laufen hinter einem OIDC-Gate: der erste Aufruf leitet auf
Keycloak um, **eine** Session gilt für jeden GUI-Port, und Grafana meldet
sich zusätzlich nativ mit dem Keycloak-User an. Das mitgelieferte
Keycloak (`deploy/keycloak/`) ist ein **austauschbares Modul**: der Gate
(`deploy/core/48-oauth2-proxy.yaml`) kennt nur Issuer- und Endpunkt-URLs.

### Das mitgelieferte Keycloak aufsetzen

```sh
# 1. Secret und Datenbank (idempotent). Auf einem bestehenden Cluster die
#    geaenderte pg_hba aus deploy/infra/00-postgres.yaml mit
#    `kubectl apply -f deploy/infra/00-postgres.yaml && kubectl -n nestling
#    rollout restart deployment/nestling-postgres` aktivieren, sonst bleibt
#    die Keycloak-Verbindung am `reject` haengen:
PW=$(openssl rand -hex 16)
kubectl create namespace keycloak --dry-run=client -o yaml | kubectl apply -f -
kubectl -n keycloak create secret generic keycloak-secrets \
  --from-literal=DB_PASSWORD="$PW" \
  --from-literal=BOOTSTRAP_ADMIN_PASSWORD="$(openssl rand -hex 12)"
cat deploy/keycloak/10-postgres-keycloak.sql | kubectl -n nestling exec -i \
  deploy/nestling-postgres -- psql -U postgres -d postgres \
  -v ON_ERROR_STOP=1 -v pw="$PW"

# 2. Keycloak, die additive Postgres-Netzfreigabe und die Caddy-Route:
#    (30-postgres-netpol.yaml oeffnet der Keycloak-Pods Port 5432 auf der
#    Nestling-PostgreSQL; auf nicht-policy-enforcing CNIs wie kindnet ist
#    es harmlos, auf allen anderen ueberlebt Keycloak nur damit.)
kubectl apply -f deploy/keycloak/00-keycloak.yaml deploy/keycloak/30-postgres-netpol.yaml
kubectl -n keycloak rollout status deployment/keycloak
kubectl apply -f deploy/keycloak/20-caddy-auth-route.yaml

# 3. Client-Secrets fuer den Gate (Dev-Werte aus dem Realm-Import; auf
#    Wiederholung zuerst das alte Secret loeschen):
kubectl -n nestling delete secret oauth2-proxy-secrets --ignore-not-found
kubectl -n nestling create secret generic oauth2-proxy-secrets \
  --from-literal=OAUTH2_PROXY_CLIENT_SECRET=nestling-dev-oauth2-gui-secret \
  --from-literal=OAUTH2_PROXY_COOKIE_SECRET="$(openssl rand -base64 16 | tr '/+' '_-' | tr -d '=')"

# 4. Gate + Caddyfile + Grafana-OIDC ausrollen (48-oauth2-proxy.yaml ist
#    Teil der deploy/core-Kustomization):
kubectl apply -k deploy/core
kubectl -n nestling rollout restart deployment/caddy
kubectl apply -k deploy/observability
kubectl -n telemetry rollout restart deployment/otel-lgtm

# 5. Login-User anlegen (Realm nestling), einmalig:
kubectl -n keycloak port-forward svc/keycloak 8085:8080
# Admin-Console: http://127.0.0.1:8085/auth/admin (keycloak-admin +
#   Passwort aus dem Secret keycloak-secrets/BOOTSTRAP_ADMIN_PASSWORD)
# Dort: realm nestling -> Users -> Add user (Email verifiziert setzen,
# Passwort im Reiter Credentials).
```

Keycloak speichert in der eigenen Datenbank auf der Nestling-PostgreSQL;
ein Pod-Restart übersteht Realm, Clients und User ohne manuelle Schritte.

### Stattdessen einen externen Keycloak einbinden

1. Im externen Keycloak: Realm mit den beiden Clients aus
   `deploy/keycloak/00-keycloak.yaml` anlegen (gleiche redirect URIs;
   Client-Secrets frei wählbar).
2. In `deploy/core/48-oauth2-proxy.yaml` die vier URLs
   (`OIDC_ISSUER_URL`, `LOGIN_URL`, `REDEEM_URL`, `OIDC_JWKS_URL`) auf
   das externe Realm zeigen lassen (Browser-URLs nach außen, Token/JWKS
   aus dem Cluster erreichbar) und das Client-Secret im
   oauth2-proxy-Secret setzen; in
   `deploy/observability/10-lgtm.yaml` die drei Grafana-URLs **und
   `GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET`** (Env-Wert am LGTM-Pod) auf das
   externe grafana-Client setzen.
3. `deploy/keycloak/` **nicht** anwenden und die Route des eventuell
   bereits angewendeten lokalen Keycloak aus dem Cluster nehmen:

   ```sh
   kubectl -n nestling delete configmap caddy-keycloak-route --ignore-not-found
   kubectl apply -k deploy/core
   kubectl -n nestling rollout restart deployment/caddy
   ```

   Caddy loggt danach nur eine harmlose Import-Warnung.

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
