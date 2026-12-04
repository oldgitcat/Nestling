# Nestling — Betriebsanleitung (MVP)

## goose im Sandbox

Der Runner startet goose nichtinteraktiv:

```sh
goose run --no-session --output-format json --with-builtin developer \
  --max-turns 40 -t "<Auftrag + Pfade>"
```

Konfiguration ausschließlich über Umgebungsvariablen (kein Keyring, kein
`goose configure`):

| Variable | Wert |
|---|---|
| `GOOSE_PROVIDER` | `openai` |
| `GOOSE_MODEL` | `NESTLING_MODEL_ID` |
| `OPENAI_HOST` | Schema + Host aus `NESTLING_MODEL_BASE_URL` |
| `OPENAI_BASE_PATH` | Pfad aus `NESTLING_MODEL_BASE_URL` + `/chat/completions` |
| `OPENAI_API_KEY` | Platzhalter `injected-by-egress-gateway`; agentgateway ersetzt ihn |
| `GOOSE_MODE` | `auto` (autonome Tool-Nutzung) |
| `GOOSE_DISABLE_KEYRING` | `1` |
| `SSL_CERT_FILE` | `/run/ate/egress-trust-bundle/trust-bundle.pem` (nur für `https`-Regeln nötig) |
| `HOME` / `XDG_CONFIG_HOME` | unter `/workspace/tmp` |

goose bekommt die Eingabedateien als Pfade unter `/workspace/input/`
genannt und schreibt Ergebnisse nach `/workspace/output/`. Der Runner erfasst
stdout als finale Antwort (das JSON-Dokument wird robust aus dem Banner
extrahiert) und sammelt die Dateien aus dem Output-Verzeichnis ein.

Das Modell muss **Tool-Calling** unterstützen, weil goose seine Developer-
Extension (Shell, Dateien lesen/schreiben) nutzt.

## Betriebsgrenze

Nestling ist ein **internes Einzelbenutzersystem**. Die GUI läuft hinter
Caddy mit einem OIDC-Gate (Keycloak-Login; eine Session gilt für alle
GUI-Ports, Grafana meldet sich nativ mit dem Keycloak-User an). Zugriff
ausschließlich über

```sh
kubectl -n nestling port-forward svc/caddy \
  8080:8080 8081:8081 8082:8082 8083:8083 8084:8084
```

und dann <http://127.0.0.1:8080> (Grafana 8081, Jaeger 8082, Prometheus 8083,
RustFS-Konsole 8084 unter `/rustfs/console/`), Login jeweils `admin`/`admin`. Beide Services sind `ClusterIP`; es gibt
keinen Ingress und keine Mandantentrennung. Der direkte App-Service
`nestling-app` hat keine eigene Anmeldung und ist nur für interne Aufrufe
(Readiness, API-Skripte) gedacht.

## Getestete Versionen

| Komponente | Version |
|---|---|
| Kubernetes (kind) | v1.37.0 |
| Agent Substrate | `v1.0.1` aus Release-Images (MicroVM-Klasse: Kata + Cloud Hypervisor) |
| Runner-Image | `python:3.12-slim` + goose 1.60.2 (stdlib-Runner) |
| goose | 1.60.2, Provider `openai` gegen einen OpenAI-kompatiblen Endpunkt |
| DBOS Transact | 3.6.0 |
| PostgreSQL | 18 (Debian, eigenes Deployment `nestling-postgres` in `nestling`; Substrate nutzt sie als externe Datenbank) |
| RustFS | 1.0.3 |
| App | Python 3.12 im Container, FastAPI 0.165, psycopg 3.3.9, boto3 1.44.7 |
| Modellendpunkt | agentgateway v1.7.0; Beispiel OpenRouter, Modell/Provider im `AgentgatewayModel` konfigurierbar |
| agentgateway | v1.7.0 (CRDs + Control Plane via Helm) |
| Grafana LGTM | Grafana 13.3.1, Loki 3.7.10, Prometheus 3.16.0 (ein Pod, ohne Tempo, Pyroscope und eigenen Collector) |
| Jaeger | 2.20.0 mit Badger auf PVC, 14 Tage Retention (v1-Query-API für Grafana) |

### Substrate-Release

Der Cluster läuft mit dem Release **v1.0.1** aus den veröffentlichten Images
(`ghcr.io/agent-substrate/substrate/<image>:v1.0.1`, `linux/amd64` und
`linux/arm64`). Ein Upgrade baut keine Images lokal. Vorher `images.tag` in
`deploy/substrate/install/substrate-install.yaml` auf das neue Release
setzen. Auf einem frischen Cluster vorher das eigene PostgreSQL
bereitstellen und bootstrappen (Schritt 3 im
[Deployment](../DEPLOYMENT.md#reihenfolge)): Substrate verbindet sich als
externe Datenbank und braucht Rollen und Grants, bevor `ate-api-server`
startet.

```sh
git -C substrate fetch --depth 1 origin tag vX.Y.Z
git -C substrate checkout vX.Y.Z
export ATE_API_POSTGRES_READ_WRITE_CONNECTION_STRING="postgresql://substrate_user:$(kubectl -n nestling get secret nestling-secrets -o jsonpath='{.data.SUBSTRATE_DB_PASSWORD}' | base64 -d)@nestling-postgres.nestling.svc.cluster.local:5432/substrate?sslmode=require"
cd substrate
go run ./cmd/ate-setup deploy ate-system \
  --config ../deploy/substrate/install/substrate-install.yaml
```

Die Install-Settings liegen als Dokument in
`deploy/substrate/install/substrate-install.yaml` und nennen nur, was von den
Installer-Defaults abweicht (reviewbar, versioniert); jede Run meldet, woher
jeder Wert stammt, und schreibt ihr Resultat ohne Secrets als Record nach
`~/.cache/ate-setup/installs/`. Connection-Strings haben bewusst keinen Flag
und gehören nicht in die Datei. Mit gesetztem String überspringt der
Installer das gebündelte PostgreSQL („Skipping bundled PostgreSQL: external
database configured"); der Owner-Pool fällt auf denselben String zurück,
passend zum einzelnen Login (`substrate_user`) aus dem Bootstrap. Die Rollen
provisioniert Substrates eigenes `setup.sql` gegen die eigene Instanz
(Deployment-Schritt 3). Das
kind-Profil bleibt an: Es installiert die In-Cluster-RustFS für Snapshots und
microVM-Assets und verdrahtet die objectstore-plugin-Sidecars.

Die Manifeste kommen weiter aus dem Tag-Checkout; `images.repo`/`images.tag` im
Dokument überspringen nur den `ko`-Build und den Push nach `localhost:5001`.
`ate-setup` selbst wird aus dem Checkout gestartet (`go run`), das Release
liefert dafür nur `kubectl-ate`. Dessen Linux-Binary gehört nach
`bin/kubectl-ate`, weil das App-Image es einbettet.

Nach einem Reinstall oder Teardown wieder anwenden:

- Den RustFS-IAM-Job
  (`deploy/substrate/42-rustfs-iam.yaml`, Aufruf im
  [Deployment](../DEPLOYMENT.md#reihenfolge)) erneut anwerfen und die
  gesicherten Artefakte zurückspielen. Rollen und Datenbanken in der eigenen
  PostgreSQL bleiben erhalten; nichts neu anlegen.
- `deploy/observability/jaeger` (2.20.0-Pin) und den Collector-Override
  anwenden; den zusätzlichen Prometheus wie unten beschrieben entfernen.
- Den CronJob `agentgateway-jwks-sync` einmal sofort auslösen; der IdP erzeugt
  beim Neuaufbau neue Schlüssel.
- Nestling-Atespace, WorkerPools und ActorTemplates neu anlegen und die
  GOLDEN TAGs abwarten.

Ein kompletter Teardown (`ate-setup delete all`) löscht `ate-system`
inklusive RustFS mit **beiden** Buckets (`ate-snapshots`, `nestling`); vorher
den Bucket `nestling` aus RustFS sichern, weil die Job-Dateien dort liegen.
Das eigene PostgreSQL in `nestling` (PVC `nestling-postgres-data`) bleibt mit
allen Daten erhalten.

## Voraussetzungen

1. **Substrate ist installiert** (`ate-system`) und die MicroVM-Klasse ist
   nutzbar: KVM auf dem Node, `microvm`-SandboxConfig `Enabled`,
   `ate.dev/kvm` als Node-Ressource. Prüfen:
   ```sh
   kubectl get sandboxconfig microvm
   kubectl get node kind-control-plane -o jsonpath='{.status.capacity.ate\.dev/kvm}{"\n"}'
   ```
2. **`kubectl-ate`** auf dem Arbeitsrechner (`go install ./cmd/kubectl-ate` im
   Substrate-Checkout) und ein `kubeconfig` auf den Cluster.
3. **Images intern verfügbar** in der kind-Registry `localhost:5001`.
4. **agentgateway** mit Gateway API CRDs installiert (siehe
   [agentgateway und Observability](#agentgateway-und-observability)).

## Images bauen

Die manuellen Build- und Push-Befehle für App, Standard-Runner und optionalen
REA-Runner stehen in [DEPLOYMENT.md](../DEPLOYMENT.md#images-bauen).

App und ActorTemplate referenzieren **per Digest gepinnte** Images. Für einen
neuen Runner-Digest einen neuen Template-Namen in
`deploy/substrate/20-runner-template.yaml` und im passenden
`NESTLING_RUNNER_PROFILES`-Eintrag eintragen. Erst umschalten, wenn das neue
Template einen Golden Tag hat. Das vorherige Template liegt in
`deploy/substrate/20-runner-template.previous.yaml` und kann für einen
Rückwechsel genutzt werden.

### Sandbox-Profile

`NESTLING_RUNNER_PROFILES` ist ein JSON-Array. Jeder Eintrag hat `id`, `label`,
`description`, `template` und `image`. Die App zeigt alle Profile in der GUI
als Sandbox-Auswahl; die API nimmt dasselbe Feld als `sandbox` an.
`NESTLING_DEFAULT_RUNNER_PROFILE` bestimmt die Vorauswahl. Ohne
`NESTLING_RUNNER_PROFILES` gilt weiterhin der einzelne Runner aus
`NESTLING_RUNNER_TEMPLATE`/`NESTLING_RUNNER_IMAGE`.

```json
[
  {
    "id": "standard",
    "label": "Standard",
    "description": "Python, Goose und allgemeine Unix-Werkzeuge.",
    "template": "nestling-runner-actorauth",
    "image": "localhost:5001/nestling-runner@sha256:..."
  },
  {
    "id": "rea",
    "label": "Reverse Engineering (REA)",
    "description": "REA, Ghidra, JADX, Frida, apktool, gdb, ...",
    "template": "nestling-runner-rea",
    "image": "localhost:5001/nestling-runner-rea@sha256:..."
  }
]
```

Das REA-Profil nutzt einen separaten WorkerPool (`11-worker-pool-rea.yaml`),
weil der Actor 2 CPU und 4 GiB bekommt; der Worker hat 5 GiB, damit der Actor hineinpasst. Der Standard-Pool bleibt unverändert.

```sh
kubectl ate create actor-template -f deploy/substrate/20-runner-template.yaml
kubectl ate get actor-template -a nestling
```

Der ActorTemplate verlangt ein **per Digest gepinntes** Image
(Substrate lehnt Tags ab, weil ein Image-Wechsel Snapshots invalidiert).

### REA-Runner (optional)

Das REA-Image erweitert den Standard-Runner um REA, Ghidra, JADX, Frida,
apktool, gdb, strace, YARA und weitere Reverse-Engineering-Werkzeuge. Es ist
deutlich größer (mehrere GiB) und braucht einen eigenen WorkerPool mit mehr
Speicher:

```sh
# Nach dem Build: Digest in deploy/substrate/20-runner-template.rea.yaml und
#    NESTLING_RUNNER_PROFILES in deploy/core/42-configmap.yaml eintragen

kubectl apply -f deploy/substrate/11-worker-pool-rea.yaml
kubectl ate create actor-template -f deploy/substrate/20-runner-template.rea.yaml
kubectl ate get actor-template -a nestling
```

Beide Templates müssen einen **GOLDEN TAG** haben, bevor die GUI sie anbietet.

## Substrate-Ressourcen

```sh
kubectl apply -f deploy/core/00-namespace.yaml
kubectl apply -f deploy/substrate/10-worker-pool.yaml
kubectl apply -f deploy/substrate/11-worker-pool-rea.yaml
kubectl ate create atespace nestling
kubectl ate create actor-template -f deploy/substrate/20-runner-template.yaml
kubectl ate create actor-template -f deploy/substrate/20-runner-template.rea.yaml
kubectl ate get actor-template -a nestling   # GOLDEN TAG muss erscheinen
```

Die Egress-Policy wird **pro Job-Actor** von der Anwendung gesetzt
(`deploy/substrate/30-egress-policy.example.yaml` ist die Vorlage): nur der Host des
Modellendpunkts auf dessen Port, sonst nichts. Für agentgateway kommt die
Actor-JWT-Injection hinzu. Details unter
[Modellzugriff](#modellzugriff-über-agentgateway).

## Secrets und Konfiguration

`nestling-secrets` enthält das PostgreSQL-Passwort der App, das
Substrate-Login (`SUBSTRATE_DB_PASSWORD`, wird beim Substrate-Install zu
`ATE_API_POSTGRES_READ_WRITE_CONNECTION_STRING`) und den S3-Schlüssel des
RustFS-Benutzers `nestling-app`. Bucket, Policy und Secret werden
[beim Deployment](../DEPLOYMENT.md#reihenfolge) eingerichtet.

Der Modellschlüssel liegt **nicht** hier, sondern in
`agentgateway-system/openrouter-api-key` (siehe unten). `deploy/examples/secret.example.yaml`
zeigt nur die Schlüsselnamen.

Wichtig: Den Modellschlüssel niemals in eine Datei im Repository schreiben.
Falls er versehentlich in einer Datei, einem Build-Kontext oder in der
Shell-History gelandet ist, bei OpenRouter rotieren und das Secret neu setzen.

### PostgreSQL

Nestling betreibt sein eigenes PostgreSQL 18 in `nestling`
(`deploy/infra/00-postgres.yaml`, Deployment `nestling-postgres`) mit drei
Datenbanken:

- `nestling`: Rolle `nestling` (SCRAM über TLS, nur diese Datenbank) für App
  und DBOS (Schema `dbos`). Der Bootstrap (`10-postgres-bootstrap.sql`)
  legt sie als normale Rolle an; ein Passwort ist nur über das Secret
  und die SCRAM-Regel erreichbar.
- `substrate`: Rollen `substrate_owner`/`substrate_readwrite` (NOLOGIN) mit
  dem einzelnen Login `substrate_user`, Mitglied beider Rollen – der
  einfache Modus, den Substrate für BYO-Datenbanken vorsieht. Rollen, Schema
  und Grants provisioniert Substrates eigenes `setup.sql` (Schritt 3 im
  [Deployment](../DEPLOYMENT.md#reihenfolge)); der Installer selbst
  provisioniert externe Datenbanken nie.
- `keycloak` (optional, nur mit dem mitgelieferten SSO-Keycloak): Rolle
  `keycloak` auf ihrer eigenen Datenbank, Bootstrap per
  `deploy/keycloak/10-postgres-keycloak.sql`, Netzpfad über die additive
  Policy `deploy/keycloak/30-postgres-netpol.yaml`.

Der Superuser `postgres` aus dem Image-Bootstrap bleibt Superuser –
PostgreSQL 18 verbietet ohnehin, ihn zu demotieren –, hat aber laut
`pg_hba.conf` keinen Netzwerkzugang: Der lokale Socket im Pod ist
vertraut, alle Netzwerk-Logins müssen TLS + SCRAM durchlaufen.

Ein init-Container generiert pro Pod-Start ein selbstsigniertes
RSA-Zertifikat. Damit funktionieren TLS und SCRAM-Channel-Binding, und das
frühere `channel_binding=disable` (Ed25519-Zertifikat des gebündelten
PostgreSQL) entfällt. Die `pg_hba.conf` ist Teil des eigenen Manifests:
kein Spiegeln von Substrates ConfigMap mehr, kein Server-Side-Apply mit
`--force-conflicts`, kein Abgleich nach Substrate-Upgrades.

Ad-hoc-psql:

```sh
kubectl -n nestling exec -it deploy/nestling-postgres -- psql -U nestling -d nestling
```

Bestehende Daten einmalig aus Substrates gebündeltem PostgreSQL umziehen
(nur für Cluster, die noch auf dem alten Setup laufen):

```sh
kubectl -n nestling scale deploy/nestling-app --replicas=0
kubectl -n ate-system exec postgres-0 -c postgres -- \
  pg_dump -U nestling -d nestling > /tmp/nestling.sql
kubectl -n nestling exec -i deploy/nestling-postgres -- \
  psql -U postgres -d nestling -v ON_ERROR_STOP=1 < /tmp/nestling.sql
kubectl -n nestling scale deploy/nestling-app --replicas=1
```

Nicht geheime Werte stehen in `deploy/core/42-configmap.yaml`;
`NESTLING_MODEL_BASE_URL` ist standardmäßig
`http://agentgateway-proxy.agentgateway-system.svc.cluster.local/v1`, und
`NESTLING_MODEL_CREDENTIAL_URI` bleibt leer.

### OpenBao (Credential-Injection)

OpenBao (`deploy/bao/00-openbao.yaml`, Namespace `bao-system`) hält die
Credentials, die Jobs für externe Services brauchen. Die Job-Egress-Policy
nennt sie als `ate-secret://bao/kv/<pfad>/<key>`; `bao-credprovider`
(`deploy/bao/20-credprovider.yaml`, Klasse „bao" im Substrate-Install)
liest sie out-of-band und das Egress-Gateway injiziert den Wert. Die
Sandbox sieht das Credential nie.

- **Persistenz:** Raft auf dem PVC `bao-data`; der `unseal`-Sidecar unsealt
  nach jedem Restart automatisch aus dem Secret `bao-unseal`. Nach einem
  Pod-Restart ist nichts nachzuholen. (Der Unseal-Schlüssel liegt damit in
  der Trust-Domain des Clusters; Upgrade-Pfad: KMS-Auto-Unseal.)
- **Secrets setzen/rotieren** (mit dem Root-Token aus dem Bootstrap):
  ```sh
  kubectl -n bao-system exec deploy/bao -c bao -- env BAO_TOKEN="$ROOT" -- \
    bao kv put -mount=kv gitlab/ci-token token=<TOKEN>
  ```
  Rotation ist derselbe Befehl; ein laufender Job, der das Credential schon
  injiziert bekommen hat, behält seinen Wert.
- **Autorisierung:** App-seitig rendert nur ein Profil mit `egress`-Feld
  die Regel; provider-seitig wird zusätzlich nur die Atespace `nestling`
  mit Pfad-Präfix `kv/` zugelassen, fail-closed. Der Provider-Token hat
  read-only auf `kv/data/*` und rotierbar via `bao token create` +
  Secret-Update + Rollout-Restart.
- **Profile konfigurieren:** `NESTLING_RUNNER_PROFILES` trägt pro Eintrag
  eine `egress`-Liste (`hostnames`, `header`, `prefix`, `credentialUri`);
  die committete Konfiguration enthält bewusst kein Ziel, die Form zeigt
  [DEPLOYMENT.md](../DEPLOYMENT.md#optional-openbao-credential-injection).
  Bei
  Registry-Flows (Harbor, Nexus) alle beteiligten Hostnamen (Registry +
  Token-Realm) in ein Feld-Objekt aufnehmen.
- **Root-Token:** nur Bootstrap; nach dem Setup revokierbar
  (`bao token revoke`).

Setup und Reihenfolge stehen in
[DEPLOYMENT.md](../DEPLOYMENT.md#optional-openbao-credential-injection).

## Modellzugriff über agentgateway

Alle Modellaufrufe gehen von der MicroVM über das Substrate-Egress-Gateway zu
**agentgateway** und von dort zu OpenRouter:

```
MicroVM (goose) ──HTTP──▶ atenet-egress ──▶ agentgateway-proxy:80 ──TLS──▶ openrouter.ai
                                              ▲
                          Secret openrouter-api-key (nur hier)
```

- Im **Beispiel** ist das Modell fest verdrahtet: `AgentgatewayModel`
  `gemini-2-5-flash-lite` bedient genau `google/gemini-2.5-flash-lite`.
  Ein anderer Modellname in der Anfrage wird mit `model_not_found` abgelehnt.
  Ein anderer Provider oder ein anderes Modell braucht ein neues
  `AgentgatewayModel` und den passenden `NESTLING_MODEL_ID`; der App-Code
  bleibt unverändert. Siehe „Anderer Modellanbieter“ unten.
- Der Schlüssel wird von agentgateway als `Authorization: Bearer …` eingesetzt.
  Der Sandbox sendet nur den Platzhalter; weder App noch MicroVM kennen den Key.
- Die Egress-Policy des Actors ist eine `http`-Regel auf
  `agentgateway-proxy.agentgateway-system.svc.cluster.local:80` plus
  Actor-JWT-Injection – kein Provider-Credential, keine MITM-CA nötig.

Installation (idempotent):

```sh
# Control Plane + CRDs: Third-Party-Helm-Charts, einmalig (offizieller Quickstart)
helm upgrade -i agentgateway-crds oci://cr.agentgateway.dev/charts/agentgateway-crds \
  --create-namespace -n agentgateway-system --version v1.7.0
helm upgrade -i agentgateway oci://cr.agentgateway.dev/charts/agentgateway \
  -n agentgateway-system --version v1.7.0 --set controller.image.pullPolicy=Always --wait

# Secret einmalig anlegen, ohne den Key in eine Datei zu schreiben
read -rsp 'OpenRouter API key: ' OPENROUTER_API_KEY; echo
kubectl -n agentgateway-system create secret generic openrouter-api-key \
  --from-literal=api-key="$OPENROUTER_API_KEY" \
  --dry-run=client -o yaml | kubectl apply -f -
unset OPENROUTER_API_KEY

# Gateway, Modell und Tracing
kubectl apply -k deploy/agentgateway
```

Prüfen:

```sh
kubectl -n agentgateway-system get gateway,agentgatewaymodel
kubectl -n agentgateway-system get agentgatewaymodel -o jsonpath='{.items[0].status.parents[0].conditions}' 
```

### Anderer Modellanbieter

Nestling ist **nicht auf OpenRouter festgelegt**. Die App sendet einen
OpenAI-kompatiblen Chat-Request an agentgateway; `NESTLING_MODEL_ID` ist die
Client-Modell-ID. Der Provider lebt ausschließlich im `AgentgatewayModel`:

- `spec.provider` auf den gewünschten Provider setzen (z. B. `OpenAI`,
  `Anthropic`, `Gemini`, `Ollama`, `Custom`).
- `spec.match.model` auf die neue Client-Modell-ID setzen und denselben Wert
  in `NESTLING_MODEL_ID` eintragen.
- `spec.policies.auth.secretRef` auf das neue Provider-Secret zeigen lassen
  (oder bei lokalen bzw. unauthentifizierten Endpunkten weglassen).
- Für OpenAI-kompatible Endpunkte `spec.baseURL` setzen; für native Provider
  die provider-spezifischen Felder (`anthropic`, `azure`, `bedrock`, ...)
  verwenden.

`NESTLING_MODEL_BASE_URL` bleibt der agentgateway-Service. Die Egress-Policy
der Sandbox bleibt ebenfalls unverändert: Nur agentgateway spricht mit dem
Provider. Das Beispiel in `deploy/agentgateway/10-openrouter.yaml` ist bewusst
OpenRouter-spezifisch; App, Sandbox und Egress-Regel sind es nicht.

### Actor-JWT am agentgateway

Jeder LLM-Aufruf ist an das Substrate-Actor-JWT gebunden:

- Der Runner sendet `X-Nestling-Actor: injected-by-egress-gateway`.
- Die vom App-Adapter erzeugte `EgressPolicy` ersetzt den Platzhalter per
  `replaceHeaders` + `actorJwt` (Audience `agentgateway`, 900 s). Der
  Egress-Gateway mintet das Token über `MintActorJwt`; die Sandbox sieht den
  Signaturschlüssel nie.
- agentgateway prüft das Token im Modus `Strict` gegen den Inline-JWKS des
  Substrate-IdP und entfernt den Header danach. Jeder so authentifizierte
  Span trägt `nestling.actor.sub`.
- Ohne gültiges Token antwortet das Gateway mit `401`.

Die Policy steht in `deploy/agentgateway/20-tracing.yaml`. Der Inline-JWKS ist
ein öffentlicher Schlüsselsatz, aber ein Snapshot. Der CronJob
`agentgateway-jwks-sync` (`deploy/agentgateway/30-jwks-sync.yaml`) hält ihn
stündlich aktuell: Er holt das Dokument über den API-Service-Proxy (der
API-Server vertraut dem IdP-Zertifikat schon) und ersetzt genau das
`jwks.inline`-Feld der Policy. Auf einem neuen Cluster, nach einer
Rotation der Actor-JWT-Schlüssel (`kubectl ate admin ...
actor-id-jwt-pool`) oder nach einem erneuten
`kubectl apply -k deploy/agentgateway` – das setzt die Policy wieder auf
den eingefrorenen Snapshot zurück – einmal sofort auslösen, statt auf die
nächste Stunde zu warten:

```sh
kubectl -n agentgateway-system delete job jwks-sync-initial --ignore-not-found
kubectl -n agentgateway-system create job --from=cronjob/agentgateway-jwks-sync \
  jwks-sync-initial
```

Bis der Sync gelaufen ist, schlagen neue Jobs mit `401` fehl.

**Rollback:** Ältere Runner-Templates senden den Platzhalter-Header nicht.
Unter `Strict` bekommen sie `401`. Der Betrieb bleibt immer `Strict`; ein
Rollback ist nur mit einem Runner-Image möglich, das den Actor-Header sendet.
Die JWT-Policy wird nicht auf `Optional` zurückgestellt.

### Fallback: Endpunkt ohne agentgateway

Für einen `https`-Endpunkt (z. B. OpenRouter direkt) bleibt die
Credential-Injection des Substrate-Egress-Gateways verfügbar: die App erzeugt
dann eine `https`-Regel mit `replaceHeaders` und `credentialUri`
(`NESTLING_MODEL_CREDENTIAL_URI` setzen), und das Gateway ersetzt den
Platzhalter. Dafür müssen zusätzlich:

- der Atespace `nestling` den Namespace `nestling` lesen dürfen (Policy wird
  nur beim Start geladen):
  ```sh
  kubectl -n ate-system patch configmap k8s-credential-provider-namespace-policy \
    --type merge -p '{"data":{"namespace-policy.yaml":"policies:\n- atespace: nestling\n  allowedNamespaces:\n  - nestling\n"}}'
  kubectl -n ate-system rollout restart deploy/k8s-credential-provider
  ```
- das `egress-trust`-Volume im ActorTemplate gemountet sein (ist es).

### agentgateway und Observability

Alles unter `deploy/observability/` sind **normale Kubernetes-Objekte** – kein
Helm-Release, kein Script, kein Sidecar. Was im Repo steht, läuft:

```sh
kubectl apply -k deploy/observability
kubectl apply --server-side --field-manager=nestling-jaeger --force-conflicts \
  -k deploy/observability/jaeger
```

- `10-lgtm.yaml` – **ein** Pod `otel-lgtm` mit Grafana 13.3.1, Loki 3.7.10
  und Prometheus 3.16.0. Tempo, Pyroscope und der Collector des Images sind
  abgeschaltet: `lgtm/run-all.sh` startet nur die drei Komponenten, und die
  eigene Datasource-Datei ersetzt die Tempo-/Pyroscope-Verweise des Images.
  Grafana auf 3000, Loki auf 3100, Prometheus auf 9090.
- `jaeger/` – persistenter Speicher für Substrates Jaeger-Deployment in
  `otel-system` (Badger auf dem PVC `jaeger-data`, 14 Tage Retention) und
  Pin auf 2.20.0. 2.21 hat die v1-Query-API entfernt, die Grafanas
  Jaeger-Datasource noch aufruft
  ([grafana/grafana-jaeger-datasource#87](https://github.com/grafana/grafana-jaeger-datasource/issues/87)).
  Wird getrennt per Server-Side-Apply angewendet, weil es in ein fremdes
  Deployment hineinpatcht.
- `prometheus.yml` – Scrape-Jobs für agentgateway, die annotierten
  Nestling-/Substrate-Pods und den Substrate-Collector. Die Datei wird per
  ConfigMap unter `/otel-lgtm/prometheus.yaml` gemountet. Nach Änderungen
  mit `promtool check config` prüfen und den Pod neu starten (oder via
  `POST /-/reload` neu laden, ohne die TSDB zu verlieren).
- `nestling-rules.yml` – Alert-Regeln für Queue-Alter, Cleanup-Fehler und
  Failure-Bursts.
- Die Service-Namen `grafana`, `loki` und `prometheus` bleiben als
  Aliase erhalten. Die App pusht das Transkript weiterhin an `loki:3100`, und die
  Port-Forwards aus der README funktionieren unverändert. Traces liegen
  ausschließlich in Jaeger (`otel-system`).

Nach der Installation im [Prometheus-UI](http://127.0.0.1:8083/targets) prüfen,
ob alle drei Scrape-Jobs (`agentgateway-proxy`, `kubernetes-pods`,
`otel-collector-self`) `UP` sind. Dann den vom kind-Setup mitgelieferten
Prometheus in `otel-system` entfernen:

```sh
kubectl -n otel-system delete deployment/prometheus service/prometheus --ignore-not-found
```

`ate-setup` legt beide Ressourcen bei einem Reinstall wieder an; danach
den Befehl erneut ausführen. Collector und Jaeger laufen weiter. Der alte
Prometheus nutzt `emptyDir`; seine Historie wird nicht migriert. Für die
lokale Prometheus-Oberfläche:

```sh
kubectl -n nestling port-forward svc/caddy 8083:8083
```

Grafana: <http://127.0.0.1:8081> (`admin` / `admin`)

```sh
kubectl -n nestling port-forward svc/caddy 8081:8081
```

- **Dashboard → Agentgateway**: Requests, Latenz, Tokens,
  Time-to-first-token und die Tabelle **LLM traces** aus Jaeger.
- **Dashboard → Substrate**: Worker-Zustände, gewünschte/bereite Worker,
  p95-Restore-Zeiten pro Phase, Router-Fehler und die Tabelle
  **Substrate API traces** aus Jaeger.
  Der Namespace-Filter der Metrik-Panels startet auf `nestling`.
- **Dashboard → Nestling Jobs**: Job-Traces aus Jaeger. Ein Klick auf die
  Trace-ID öffnet den Trace im Dashboard **Nestling Trace**.
- **Dashboard → Nestling Trace**: öffnet einen Trace per `var-trace_id`; die
  Job-Seite verlinkt genau dorthin.
- **Dashboard → Nestling Logs**: archiviertes goose-Transkript und stderr.
- **Explore → Jaeger**: Service wählen, Operation/Tags filtern, Trace öffnen.
  Der Service-Graph der Datenquelle nutzt die Dependencies-API; Spans verlinken
  per Trace-ID in Loki. Die Jaeger-UI bleibt unter
  <http://127.0.0.1:8082> erreichbar:
  ```sh
  kubectl -n nestling port-forward svc/caddy 8082:8082
  ```
- Der LGTM-Pod nutzt das PVC `lgtm-data` (10 GiB, `local-path`). Logs und
  Metriken überleben Pod-Neustarts. Retention: Loki 7 Tage
  (`LOKI_EXTRA_ARGS`), Prometheus 15 Tage (Default). Jaeger speichert auf dem
  PVC `jaeger-data` (5 GiB) mit 14 Tagen Retention. Es gibt kein Backup; bei
  Verlust des kind-Nodes ist die Telemetrie weg. Die Jobdaten selbst liegen in
  PostgreSQL (`nestling`) und RustFS (`ate-system`) und sind davon nicht betroffen.

#### Gemeinsame Trace-Ansicht

Sobald der LGTM-Pod und der Substrate-Collector bereit sind, den Collector-Override
anwenden (nur extra ConfigMap, Mount und Argumente; keine Änderung am
Upstream-Checkout):

```sh
kubectl apply --server-side --field-manager=nestling-collector-config --force-conflicts \
  -k deploy/observability/substrate/collector
kubectl -n otel-system rollout status deployment/opentelemetry-collector
kubectl ate get actor -a nestling --trace
```

Der Collector exportiert **alle** Spans nach Jaeger. Das gilt für
Substrate-Spans, die Nestling-Job-Spans aus der App und seit der Umstellung
auch für die agentgateway-Spans: `deploy/agentgateway/20-tracing.yaml` zeigt
auf den Collector. Dadurch enthält derselbe Trace in Jaeger `nestling`,
`agentgateway` und – soweit vorhanden – Substrate.
Derselbe Collector schickt seine Logs über `otlphttp/loki` direkt an
`loki.telemetry.svc.cluster.local:3100/otlp`; der LGTM-Pod läuft ohne eigenen
Collector.
Es gibt keinen Import alter Jaeger-Traces und keine automatische
Ende-zu-Ende-Korrelation zwischen Substrate und Nestling; Nestling korreliert
seine Jobs per `traceparent` mit den LLM-Aufrufen von goose.

Grafana liest Traces über die provisionierte Jaeger-Datasource (`uid:
jaeger`); **Nestling Jobs**, **Nestling Trace**, die LLM-Traces im
Agentgateway-Dashboard und die API-Traces im Substrate-Dashboard nutzen sie.
**Nestling Logs** nutzt Loki. Die Job-Seite verlinkt in **Nestling Trace**.
Alte Tempo-Traces sind nicht mehr erreichbar; die Dateien unter `/data/tempo`
im LGTM-PVC können gelöscht werden, sobald sie nicht mehr gebraucht werden.

#### Goose-Skills im Job-Trace

Im Dashboard **Nestling Trace** (oder in der Jaeger-UI) die Job-Trace-ID
öffnen. `nestling.job`
zeigt Jobstatus, Laufzeit und die von goose gemeldeten Token-Zähler (falls
verfügbar). Seine `goose.tool`-Spans zeigen Toolnamen und Ergebnisstatus. Ihre
Zeitangaben stammen aus Goose-Nachrichten in Sekundenauflösung; sie sind keine
präzisen Tool-Zeitmessungen.

- `goose.skill.configured` ist ein Ereignis für einen vor Ausführung gefundenen
  Skill, kein Benutzungsnachweis. `developer` ist eine konfigurierte Extension,
  kein Skill.
- Nur ein bestätigter `load_skill`-Aufruf für den Skill selbst ergibt
  `goose.skill.state=loaded`. Fehlende Antworten bleiben `load_requested`,
  Tool-Fehler werden `load_failed`. Ein geladener Skill ist kein Beleg für
  Ergebnisqualität. Die Versionsangabe ist optional und stammt aus den
  vor dem Start erfassten `SKILL.md`-Metadaten.
- Nur die App sendet die gefilterten Daten über `NESTLING_OTLP_TRACES_URL`
  zum Collector. Tool-Argumente/-Ausgaben, Prompts und Dateiinhalte werden
  nicht exportiert. Die MicroVM bekommt keine weitere Egress-Freigabe.
  Ohne vollständiges Goose-JSON, z. B. bei einem Prozessabbruch, können
  die jeweiligen Skill-, Tool- und Token-Angaben fehlen.

#### Vertrauensmodell der Traces

Nicht alle Spans sind gleich belastbar:

- **`agentgateway`-Spans** werden vom Gateway außerhalb der Sandbox erzeugt.
  Die Sandbox kann sie nicht direkt fälschen. Sie zeigen die LLM-Aufrufe, die
  das Gateway tatsächlich gesehen hat (Modell, Tokens, Latenz, Status,
  Provider). Zusätzlich trägt jeder authentifizierte Call
  `nestling.actor.sub=actor/nestling/nestling-job-<job-id>`.
- **`nestling.job`**, **`goose.tool`**, **`goose.skill`** und
  **`goose.subagent`** werden von App/Runner aus dem Goose-Transcript gebaut.
  Der Runner läuft in der Sandbox; ein kompromittierter Agent kann diese
  Angaben auslassen oder falsch berichten. Die App validiert Form und Grenzen,
  aber nicht die Wahrheit.
- **Loki-Transcript** ist ebenfalls selbstberichtet und kann gefälscht werden.
- Das **`traceparent`** kommt von der App, wird aber im Sandbox-Prozess
  verwendet. Ein kompromittierter Runner könnte eigene Modellaufrufe mit einem
  anderen Trace-Header auslösen. Die Gateway-Spans tragen aber weiterhin die
  authentifizierte Actor-ID; darüber bleibt der Call dem Job zuordenbar, auch
  wenn die Trace-Gruppierung auseinanderfällt.
- **Ohne gültiges Actor-JWT** antwortet agentgateway mit `401`. Der
  Egress-Gateway setzt das Token; die Sandbox kann es weder erzeugen noch
  durch einen anderen Actor ersetzen.

Für Audit-Zwecke sind die Gateway-Spans und -Metriken die belastbarere Quelle;
Runner-Spans und Transcript sind Diagnosehilfen. Die Actor-ID ist jetzt
kryptografisch an den Gateway-Call gebunden; die selbstberichteten
Goose-Details bleiben trotzdem untrusted.

#### Subagents im Job-Trace

Goose kann Arbeit über das `delegate`-Tool an Subagents geben. Nestling
erkennt den Delegationsaufruf und den Subagent-Status und hängt einen
`goose.subagent`-Span unter den zugehörigen `goose.tool`-Span:

```text
nestling.job
└── goose.tool (delegate)
    └── goose.subagent (session_id, outcome, foreground)
```

Der Span trägt die Subagent-Session-ID, den Status (`completed`, `error` oder
`unknown`) und die Zeitfenster aus den Goose-Systemnachrichten. Die
Delegations-Instruktionen selbst werden nicht nach Jaeger exportiert.

Wichtig: Der `goose run --output-format stream-json`-Hauptstrom enthält nur
die Delegations-Hülle und Statusmeldungen, nicht die einzelnen Tool-Aufrufe
des Subagents. Dessen interne Schritte sind daher aktuell nicht als eigene
Child-Spans sichtbar; sie tauchen auch nicht im Roh-Transkript in Loki auf,
wenn Goose sie nicht selbst dort ausgibt. LLM-Aufrufe des Subagents laufen
über denselben `traceparent` und erscheinen als `agentgateway`-Spans im
selben Job-Trace, sind aber nicht dem Subagent-Span zugeordnet.

#### Live-Transkript in der GUI, Archiv in Loki

Der Runner schreibt das goose-Transkript als `stream-json` nach
`/workspace/tmp/goose.jsonl` (plus `goose.err`). Der Workflow zieht neue Bytes
über denselben Runner-Tunnel und schiebt sie nach Loki. Die Sandbox bekommt
**keinen** Loki-Zugang; die App ist der einzige Absender.

Die **Job-Detailseite** zeigt das Transkript live:

- Die Karte **Goose-Transkript** pollt alle 1,5 s
  `/api/jobs/<job-id>/transcript`.
- Der Endpunkt liest die letzten 500 Zeilen aus Loki und liefert sie
  chronologisch. Der Browser spricht nie direkt mit Loki.
- Jeder Job hat seinen eigenen Stream. Bei mehreren gleichzeitigen Jobs
  (Konkurrenz 2) öffnest du einfach mehrere Job-Seiten; sie vermischen sich
  nicht.
- Nach dem Terminal-Status lädt die Seite einmal neu und zeigt das
  vollständige Transkript aus Loki.

Grafana bleibt das **Archiv**, nicht die primäre Live-Ansicht:

- Dashboard **Nestling Logs** öffnen. Oben steht die Tabelle
  **Alle Jobs (7 Tage)** mit Job-ID und Zeilenzahl; ein Klick auf eine ID
  bietet **Transkript öffnen** und **In Nestling öffnen**.
- Die Job-ID ist zusätzlich als Dropdown-Variable verfügbar; die Auswahl
  filtert beide Panels. Die Tabelle enthält auch Jobs, deren Datenbankzeile
  bereits gelöscht ist, solange ihre Logs noch in Loki liegen.
- Auto-Refresh steht auf 30 s; für echtes Streaming kann in
  **Explore → Loki** die Query `{app="nestling", job_id="<id>"}` mit
  **Live** geöffnet werden.
- Die Panels filtern `{app="nestling", stream="goose"}` bzw.
  `{app="nestling", stream="err"}`.

`NESTLING_LOKI_URL` steht bereits in `deploy/core/42-configmap.yaml`. Leer lassen
deaktiviert Relay, GUI-Transkript und Grafana-Archiv. `--debug` für
vollständige Tool-Responses ist optional und wird im ActorTemplate über
`NESTLING_GOOSE_DEBUG=1` gesetzt. Standard ist aus.

**Sicherheitsmodell des Transkripts:** Der Relay ist ein Pull aus der Sandbox
über den bestehenden Runner-Kanal. Die Sandbox erhält dadurch **keine** Route
zu Loki, S3, Postgres oder Kubernetes und keine App-Credentials. Sie bestimmt
nur den Inhalt ihrer eigenen Logdateien; die App behandelt das als
untrusted Daten und escaped die HTML-Ausgabe. Die Isolationsgrenze bleibt die
MicroVM (Kata + Cloud Hypervisor), nicht der Log-Kanal. Log-Inhalte können
trotzdem irreführend sein (z. B. gefälschte Zeilen oder ANSI-Sequenzen) und
sollten nicht als vertrauenswürdiges Audit-Log gelten.

Das Transkript enthält Prompts, Tool-Argumente und Tool-Ergebnisse. Loki ist
unauthentifiziert und nur im Cluster erreichbar; die Daten nicht nach außen
exportieren. Der Relay ist best-effort: Bei einem Loki-Ausfall läuft der Job
weiter, und die App versucht es nach einem kurzen Backoff erneut.

Pod-stdout/stderr werden nicht mehr zusätzlich über den Collector
eingesammelt. Für Kubernetes-übliche Pod-Logs reicht `kubectl logs`; die
Job-Transkripte kommen weiterhin über den App-Relay nach Loki.

## Deployment

> Installation ohne Internetzugang: [AIRGAPPED.md](AIRGAPPED.md).

Reihenfolge: Datenbank und RustFS zuerst, dann die App (sie prüft Postgres und
RustFS beim Start; bei Fehlschlag startet Kubernetes den Pod neu).

```sh
kubectl apply -k deploy/core
kubectl -n nestling rollout status deploy/nestling-app
```

Vor der App muss agentgateway laufen (`kubectl apply -k deploy/agentgateway`),
sonst schlagen alle Jobs mit einem Verbindungsfehler fehl.

**Genau eine App-Replica** (`Recreate`): die DBOS-Queue läuft mit globaler
Concurrency 2 (`NESTLING_JOB_CONCURRENCY`), aber der Reaper darf nicht doppelt
laufen. Die Queue-Konfiguration wird bei jedem Start per `register_queue(...
 on_conflict="always_update")` aktualisiert, damit eine Code-Änderung nicht
von einer alten Queue-Zeile überschrieben wird.

## Beispieljob

```sh
kubectl -n nestling port-forward svc/caddy \
  8080:8080 8081:8081 8082:8082 8083:8083 8084:8084
```

UI: <http://127.0.0.1:8080> (Keycloak-Login) — Auftrag eintippen,
optional Dateien anhängen.
Das **Goose-Transkript** steht live auf der Job-Detailseite; mehrere Jobs
haben jeweils ihren eigenen Stream. Der **Grafana-Logs**-Button öffnet das
Archiv `Nestling Logs` mit `var-job_id=<job-id>` und 30-s-Refresh. Der
**Trace**-Button öffnet das Dashboard `Nestling Trace` mit
`var-trace_id=<trace-id>` über die deterministische Job-Trace-ID.
Voraussetzung ist der Grafana-Port-Forward; die Basis-URL kommt aus
`NESTLING_GRAFANA_URL`. Grafana erlaubt anonymes Lesen, damit die Links ohne
Login funktionieren; Änderungen brauchen den Keycloak-Login (Grafana
provisioniert den User beim ersten nativen Login).

API (Skripte umgehen das Gate über den direkten App-Service; das Gate ist
Browser-Authentifizierung, die App selbst hat bewusst kein Login):

```sh
kubectl -n nestling port-forward svc/nestling-app 8090:8080
curl -X POST http://127.0.0.1:8090/api/jobs \
  -F 'instruction=Lies die Textdatei, fasse sie zusammen und speichere summary.txt.' \
  -F 'files=@text.txt;type=text/plain'
# Optional ein anderes Sandbox-Profil:
curl -X POST http://127.0.0.1:8090/api/jobs \
  -F 'instruction=Analysiere die Binärdatei.' \
  -F 'sandbox=rea' \
  -F 'files=@sample.bin;type=application/octet-stream'
curl http://127.0.0.1:8090/api/jobs/<id>
curl -OJ http://127.0.0.1:8090/api/jobs/<id>/artifacts/<artifact-id>
```

Ergebnis im Testlauf: Status `succeeded`, finale Antwort gesetzt,
`summary.txt` als Output-Artefakt herunterladbar, danach **kein Actor mehr**
im Atespace.

## Viele Jobs auf einmal

Ein Burst von 100 `POST /api/jobs` startet **keine 100 MicroVMs**. Es passiert
Folgendes:

1. Die App schreibt 100 Zeilen in `jobs` und 100 DBOS-Workflows in die Queue.
   Die DBOS-Queue liegt in derselben Postgres-Instanz (Schema `dbos`).
2. Nur **zwei** Workflows laufen gleichzeitig; die anderen 98 warten in der
   Queue. Pro laufendem Workflow entsteht genau eine MicroVM.
3. Die Job-Erstellung ist begrenzt: höchstens vier Job-Requests werden
   gleichzeitig geparst, gepuffert und in Postgres/RustFS angelegt. Der Rest
   wartet, ohne unbegrenzt Verbindungen oder Dateipuffer zu öffnen.
4. Die UI zeigt die letzten 200 Jobs (`list_jobs`-Limit). Mehr braucht
   Pagination; für 100 reicht es.
5. Die Laufzeit addiert sich: Bei 100 Jobs und zwei Slots sind es 50 Wellen.
   Ein Job mit vollem 900-s-Timeout blockiert seinen Slot entsprechend lange;
   die letzte Welle kann also theoretisch viele Stunden später starten.

Was **nicht** passiert: 100 Actors gleichzeitig, 100 `kubectl-ate proxy` oder
100 parallele Modellaufrufe. Die Substrate-Worker-Pool-Reserve ist auf drei
Worker erhöht (zwei Jobs plus Golden-Tag-Headroom).

Die Grenze lässt sich über `NESTLING_JOB_CONCURRENCY` anpassen. Mehr als zwei
parallele Jobs brauchen mehr Worker-Kapazität und mehr Modell-Kontingent; die
App bleibt bei einer Replica, solange der Reaper nicht per Leader-Election
abgesichert ist.

Lasttest (kind, 2026-11-20): 100 Submissions in ~1 s angenommen, danach
**2 running / 98 queued**, 100 Cancels mit HTTP 200, keine Fehler im App-Log,
keine zurückgebliebenen Actors, 3 Worker-Pods, 17 idle DBOS-Pool-Verbindungen
+ 1 aktive Query. Die UI zeigte 129 Jobs (100 neue plus 29 alte) innerhalb des
200er-Limits.

## Abbruch, Timeout, Diagnose

```sh
curl -X POST http://127.0.0.1:8090/api/jobs/<id>/cancel
kubectl -n nestling logs deploy/nestling-app --tail=100
kubectl -n nestling exec deploy/nestling-postgres -- psql -U nestling -d nestling \
  -c "select id, status, error_code, left(error,200) from jobs order by created_at desc limit 5;"
kubectl ate get actor -a nestling
```

- **Abbruch**: `cancel_requested` in der DB; der Workflow ruft `/cancel` im
  Runner auf, der den Agentenprozess beendet. Bei `queued` wird der
  DBOS-Workflow verworfen und der Job direkt `cancelled`.
- **Timeout**: Der Runner beendet den Agentenprozess nach `timeout_seconds`
  und meldet `timeout`; der Workflow setzt `failed`/`timeout`.
- **Cleanup-Fehler** bleiben in `jobs.cleanup_error` sichtbar und werden vom
  Reaper (Default: alle 60 s) wiederholt.

## Netzwerkdurchsetzung

Der Actor erhält ausschließlich eine Egress-Regel für
den agentgateway-Service auf Port 80 (HTTP, ohne Credential). Praktisch geprüft:

| Ziel | Ergebnis |
|---|---|
| `agentgateway-proxy.agentgateway-system.svc.cluster.local:80` | Modellaufruf erfolgreich, Key setzt agentgateway ein |
| `openrouter.ai` | von der MicroVM nicht erreichbar (nur agentgateway spricht mit OpenRouter) |
| `example.com` | `Name or service not known` (DNS/Egress verweigert) |
| Kubernetes-API, Postgres, RustFS | aus dem Sandbox nicht erreichbar |

Der Runner bekommt **keine** Storage-, DB- oder Modell-Zugangsdaten. goose
sendet nur einen Platzhalter; den echten Key setzt agentgateway außerhalb des
Sandbox ein. `nestling-secrets` enthält nur Postgres- und S3-Werte (geprüft),
und in den App-Logs steht kein `sk-or-v1`.

## Persistenz und Neustart

PostgreSQL (in `nestling`) und RustFS (in `ate-system`) nutzen PVCs. Ein
App-Neustart (`rollout restart`) erhält Jobs, Antworten und Artefakte; geprüft mit einem
abgeschlossenen Job
(Download nach Neustart = HTTP 200).

DBOS journalliert die Workflow-Schritte. Beim Start werden nicht
abgeschlossene Workflows wieder aufgenommen; der Actor-Name ist aus der
Job-ID abgeleitet (`nestling-job-<uuid>`), sodass ein Wiederanlauf den
vorhandenen Actor weiterbeobachtet statt einen zweiten zu starten.
`SetWorkflowID(..., "return-existing")` verhindert doppeltes Einreihen.

## Betriebshärtung

- **Readiness:** `/readyz` prüft PostgreSQL und RustFS. Kubernetes nutzt
  `/readyz` als Readiness- und Startup-Probe; `/healthz` bleibt Liveness.
- **Metriken:** `/metrics` liefert Jobzahlen nach Status, älteste wartende
  Jobs, Cleanup-Fehler und terminale Jobs der letzten Stunde. Prometheus
  scrapt die App über die Pod-Annotationen; Alert-Regeln liegen in
  `deploy/observability/nestling-rules.yml`. Ein Alertmanager ist nicht
  installiert: Regeln sind in Prometheus/Grafana sichtbar, lösen aber keine
  Benachrichtigungen aus.
- **Retention:** `NESTLING_JOB_RETENTION_DAYS` entfernt terminale Jobs und
  ihre RustFS-Objekte nach Ablauf. `0` deaktiviert die Retention. Der Reaper
  löscht erst die Objekte und danach die Datenbankzeile.
- **Leader Election:** Der Reaper hält einen PostgreSQL-Advisory-Lock. Weitere
  App-Replicas warten, statt Cleanup doppelt auszuführen.
- **Streaming:** Uploads werden nicht mehr komplett im App-Speicher gehalten;
  sie gehen als Stream nach RustFS. Outputs werden über einen begrenzten
  Spooled-Temporary-Stream veröffentlicht.
- **Netzwerk:** PostgreSQL läuft in `nestling`, RustFS in `ate-system`.
  Die Ingress-Policy `nestling-postgres` in
  `deploy/infra/00-postgres.yaml` gibt den App-Pods (Port 5432) und
  Substrates `ate-api-server` den Zugang; die additive Policy in
  `deploy/keycloak/30-postgres-netpol.yaml` (nur mit dem mitgelieferten
  Keycloak anwenden) öffnet Port 5432 zusätzlich für die Keycloak-Pods;
  `deploy/substrate/41-rustfs-nestling.yaml` öffnet Port 9000 für den
  App-Pod.
  Weitere Egress-Pfade bleiben bewusst offen, weil der Adapter Substrate und
  die Kubernetes-API erreicht.
- **Shutdown:** Beim App-Stopp werden Reaper und DBOS kurz drainiert, dann
  Verbindungspool und Loki geschlossen. Nicht abgeschlossene Workflows werden
  beim nächsten Start durch DBOS wieder aufgenommen.
- **Jobs-UI:** Liste und API unterstützen `q`, `status`, `limit` und `offset`.
  Die UI zeigt standardmäßig 50 Jobs; maximal 200 pro Seite.
- **Trace-Korrelation:** Job-ID, deterministische Trace-ID, Loki-Labels und
  Trace-Link sind in API und Jobdetail sichtbar.

## Tests

Die manuellen Befehle für den temporären PostgreSQL-Testcontainer, pytest und
Ruff stehen in [DEPLOYMENT.md](../DEPLOYMENT.md#tests-und-lint). Abgedeckt:
Validierung, Limits, Zustandsübergänge, End-to-End mit Fake-Adapter,
Modellfehler ohne Retry, Timeout, Abbruch in der Queue, Idempotenz beim
erneuten Einreihen, UI-Escaping, die Egress-Regel-Erzeugung für `http`
(agentgateway) und `https` (Credential-Injection), die Cleanup-Abfrage (nur
terminale Jobs), Deployment-Konsistenz (Runner-Image/Template), sichere
`Content-Disposition`-Header, Output-Dateinamen mit Leerzeichen,
`stream-json`-Parsing und die Loki-Label-/Batch-Erzeugung.

Der Fake-Adapter (`tests/support/fake_substrate.py::FakeSubstrate`) startet den
echten Runner lokal, aber ohne Kubernetes/MicroVM; goose wird dabei durch
`tests/support/fake_goose.py` ersetzt. Beides ist klar als Test-Double gekennzeichnet;
der echte goose-Lauf wurde separat im Cluster geprüft.

## Abnahmekriterien

| # | Kriterium | Status |
|---|---|---|
| 1 | Job über die Oberfläche erstellt | ✅ UI + API; UI-Formular gerendert, API-Lauf ausgeführt |
| 2 | Eingabedatei kommt im Runner an | ✅ |
| 3 | Eigene MicroVM | ✅ `sandboxRuntime.sandboxClass: microvm` |
| 4 | goose ruft Modellendpunkt auf | ✅ goose 1.60.2 im Sandbox → agentgateway → Beispiel-Provider; Modell/Provider konfigurierbar |
| 5 | Antwort + `summary.txt` abrufbar | ✅ |
| 6 | Status/Dateien nach Neustart erhalten | ✅ |
| 7 | Abbruch und Timeout stoppen die Ausführung | ✅ Abbruch live; Timeout automatisiert |
| 8 | Worker-Neustart definiert | ⚠️ DBOS-Recovery + Idempotenz implementiert und getestet (Enqueue); echter Crash-Restart nicht ausgeführt |
| 9 | Nicht erlaubte Netzwerkziele blockiert | ✅ |
| 10 | Keine MicroVM bleibt dauerhaft zurück | ✅ |
| 11 | Keine Secrets in Logs/Ergebnissen | ✅ |

## Bekannte Einschränkungen

- **agentgateway muss laufen**: ohne Gateway (oder mit abweichendem Modellnamen)
  schlagen Jobs fehl; die Sandbox hat keinen direkten Weg zu OpenRouter mehr.
- **Modell ist im Beispiel fest**: Das ausgelieferte `AgentgatewayModel`
  bedient nur `google/gemini-2.5-flash-lite`. Ein anderes Modell oder ein
  anderer Provider braucht ein neues `AgentgatewayModel` und den passenden
  `NESTLING_MODEL_ID`; die App bleibt provider-agnostisch.
- **Actor-JWT-Inline-JWKS**: `deploy/agentgateway/20-tracing.yaml` enthält den
  öffentlichen JWKS des Substrate-IdP als Snapshot; der CronJob
  `agentgateway-jwks-sync` (`deploy/agentgateway/30-jwks-sync.yaml`) ersetzt
  das Feld stündlich und lässt sich nach einer Schlüssel-Rotation sofort
  auslösen. Ältere Runner-Templates ohne den Actor-Platzhalter sind unter
  `Strict` ebenfalls nicht kompatibel.
- **Provider-Secret nur im Gateway-Namespace**: Im Beispiel liegt
  `openrouter-api-key` in `agentgateway-system`; bei einem anderen Provider
  entsprechendes Secret dort anlegen. Für den `https`-Fallback
  (Credential-Injection) muss es zusätzlich in `nestling` liegen.
- **Jaeger ist auf 2.20.0 gepinnt**: Grafanas Jaeger-Plugin fragt die
  v1-Query-API ab (`/api/services`, `/api/traces`). Jaeger 2.21 hat sie
  entfernt; 2.20.0 ist die letzte Version, mit der die Datenquelle vollständig
  funktioniert. Sobald
  [grafana/grafana-jaeger-datasource#87](https://github.com/grafana/grafana-jaeger-datasource/issues/87)
  gemerged und veröffentlicht ist, kann der Image-Pin in
  `deploy/observability/jaeger/11-jaeger.yaml` entfallen.
  Jaeger speichert auf dem PVC `jaeger-data` (14 Tage Retention).
- **RustFS-Zugang**: Bucket, Benutzer `nestling-app` und Bucket-Policy
  provisioniert der Job `nestling-rustfs-iam`
  (`deploy/substrate/42-rustfs-iam.yaml`, Aufruf in
  [DEPLOYMENT.md](../DEPLOYMENT.md#reihenfolge)); er ist idempotent und wird
  nach einem RustFS-Wipe oder Substrate-Reinstall einfach erneut angeworfen.
  Die App darf im Bucket
  `nestling` lesen, schreiben und löschen, aber weder Buckets anlegen noch
  `ate-snapshots` lesen.
- **Observability ist Dev-Setup**: Grafana ohne Auth-Härtung (Keycloak-Login für Änderungen, anonymes Lesen),
  nur per Port-Forward erreichbar. Der LGTM-Pod speichert Loki und
  Prometheus auf dem PVC `lgtm-data` (10 GiB, `local-path`).
  Retention: Loki 7 Tage, Prometheus 15 Tage, Jaeger 14 Tage. Es gibt kein
  Backup; bei Verlust des kind-Nodes ist die Telemetrie weg, die Jobdaten in
  PostgreSQL/RustFS bleiben erhalten.
- **MITM-Trust** (nur `https`-Fallback): Der Actor braucht das
  `egress-trust`-Volume im Template und `SSL_CERT_FILE` in goose.
- **goose-Image ist groß**: der goose-Binary ist ~204 MB; der Runner-Pull ist
  entsprechend. Das Image wird beim Build aus GitHub geholt, der laufende Job
  braucht nur agentgateway.
- **Tool-Calling nötig**: goose nutzt die Developer-Extension; Modelle ohne
  Function-Calling funktionieren nicht.
- **Internet nötig**: agentgateway spricht TLS mit dem konfigurierten
  Provider (im Beispiel openrouter.ai).
- **Zwei Jobs gleichzeitig** (Queue-Concurrency 2, konfigurierbar), eine
  App-Replica. Weitere Jobs warten in der Queue; die UI zeigt die letzten 200.
- **Keine automatische Wiederholung** fehlgeschlagener Agentenläufe.
- **Kein Auth/keine Mandanten**; nur Port-Forward.
- **Timeout-Live-Test** bei 900 s nicht abgewartet; durch automatisierten
  Test mit 2 s Limit abgedeckt.
- **Echter Worker-Crash** während eines Laufs wurde nicht ausgeführt.
- **Transkript-Relay ist best-effort**: Bei einem Loki-Ausfall läuft der Job weiter,
  die App versucht den Relay nach einem Backoff erneut. Logs, die vor dem
  Löschen des Actors nicht übertragen wurden, sind verloren.
