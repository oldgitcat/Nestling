# Nestling

Nestling ist eine interne Einzelbenutzer-Web-App, die einen Auftrag in einer
eigenen **Agent-Substrate-MicroVM** ausführt. In der VM läuft **goose**; die App
verwaltet Jobs, Eingaben, Status, Logs und Ergebnisdateien.

Der Fokus liegt auf einer klaren Trennung: Die Sandbox bekommt keine
Datenbank-, Storage- oder Kubernetes-Zugangsdaten und erreicht nur den
Modell-Proxy. Alles andere läuft über die Anwendung.

> **Status:** MVP läuft in einem kind-Cluster mit Substrate (Kata +
> Cloud Hypervisor), goose 1.60.2, agentgateway, PostgreSQL, RustFS, dem
> Grafana-LGTM-Stack und Jaeger. Interne Entwicklungs- und
> Einzelbenutzerumgebung; die GUI liegt hinter Caddy mit einem
> Keycloak-Login (Single Sign-On, siehe DEPLOYMENT.md).

## Features

- Job über Web-UI oder JSON-API anlegen, optional Dateien hochladen.
- **Sandbox-Profil pro Job wählbar**: Standard oder Reverse Engineering (REA)
  mit Ghidra, JADX, Frida, apktool und weiteren RE-Werkzeugen.
- **Eine MicroVM pro Job**, kein Container-Fallback.
- goose mit OpenAI-kompatiblem Endpunkt über **agentgateway**; Provider und
  Modell sind im `AgentgatewayModel` konfigurierbar (Beispiel:
  OpenRouter/`google/gemini-2.5-flash-lite`).
- Eingaben und Ergebnisse über einen HTTP-Tunnel in die VM und zurück; keine
  S3-/Postgres-/Kubernetes-Credentials in der Sandbox.
- Egress aus der VM ausschließlich zu agentgateway. Kein direkter
  OpenRouter-Zugriff, kein DNS zu fremden Hosts.
- Dauerhafte DBOS-Workflows, Abbruch, Timeout, Cleanup und Reaper.
- **Zwei Jobs gleichzeitig** (`NESTLING_JOB_CONCURRENCY`, Default 2); weitere
  Jobs warten in der Queue. Ein Burst von 100 Jobs startet keine 100 VMs.
- Live-Transkripte in der GUI, archiviert in Loki; per-Job-Buttons für
  Grafana-Logs und -Traces.
- `delegate`-Subagents als eigene `goose.subagent`-Spans unter dem Job-Trace.
- Readiness-/Liveness-Probes, Prometheus-Metriken, Reaper-Leader-Lock,
  Job-Retention und paginierte Jobs mit Suche.
- Traces von App, agentgateway und Substrate über einen OTel-Collector nach
  Jaeger.
- LLM-Aufrufe sind mit einem signierten Substrate-Actor-JWT authentifiziert;
  agentgateway-Spans tragen `nestling.actor.sub`.

## Architektur

```mermaid
flowchart TB
    B[Browser] --> A[FastAPI + DBOS]
    A --> PG[(PostgreSQL)]
    A --> S3[(RustFS ate-system)]
    A --> SUB[Substrate-Adapter]
    SUB --> VM[MicroVM pro Job]
    VM --> R[Runner]
    R --> G[goose]
    G --> AGW[agentgateway]
    AGW --> OR[OpenRouter]
    A --> LGTM[Grafana LGTM<br/>Grafana · Loki · Prometheus]
    A --> COL[OTel-Collector]
    COL -- logs --> LGTM
    COL -- traces --> JAEGER[(Jaeger)]
    AGW -. metrics .-> LGTM
    COL -. metrics .-> LGTM
```

Der Job-Workflow:

```text
POST /api/jobs
  → Job + Artefakte in Postgres/RustFS
  → DBOS-Queue
  → Actor/MicroVM aus dem Runner-Template
  → POST /run, PUT /inputs/<name>, POST /start
  → goose schreibt stream-json nach /workspace/tmp
  → GET /status, GET /outputs/<name>
  → Ergebnisse in RustFS, Logs nach Loki
  → Actor löschen
```

## Stack

| Aufgabe | Komponente |
|---|---|
| Backend und UI | FastAPI, Jinja2, serverseitig gerendert |
| Workflow | DBOS Transact 3.6 |
| Metadaten | PostgreSQL 18, eigenes Deployment `nestling-postgres` in `nestling` (Substrate verbindet sich extern) |
| Dateien | RustFS in `ate-system` (S3-kompatibel) |
| Isolation | Agent Substrate, MicroVM (Kata + Cloud Hypervisor) |
| Agent | goose 1.60.2 |
| Modellzugriff | agentgateway v1.7.0; Provider/Modell konfigurierbar (Beispiel: OpenRouter) |
| Logs | Loki 3.7.10 im Grafana-LGTM-Pod |
| Traces | Jaeger 2.20 (Badger auf PVC, 14-Tage-Retention; Datenquelle für Grafana) |
| Metriken | Prometheus 3.16.0 im Grafana-LGTM-Pod |
| Dashboards | Grafana 13.3.1 im Grafana-LGTM-Pod |
| Deployment | Kubernetes-Manifeste, `kubectl apply` / `kubectl apply -k` |

## Schnellstart

Voraussetzungen:

- Kubernetes-Cluster mit Substrate in `ate-system` und nutzbarer
  MicroVM-Sandbox (KVM).
- `kubectl` und `kubectl-ate`.
- Images in der kind-Registry `localhost:5001`.
- agentgateway mit Gateway-API-CRDs.

Die vollständige, geprüfte Reihenfolge – Images bauen, Secrets, Substrate-
Ressourcen, agentgateway und Observability – steht in
[`docs/OPERATIONS.md`](docs/OPERATIONS.md). Danach reichen diese
Port-Forwards:

```sh
kubectl -n nestling port-forward svc/caddy \
  8080:8080 8081:8081 8082:8082 8083:8083 8084:8084
kubectl -n telemetry port-forward svc/loki 3100:3100
```

Alle GUIs laufen über Caddy hinter dem OIDC-Gate: der erste Aufruf leitet
auf den Keycloak-Login um, **eine** Session gilt für jeden Port, und
Grafana meldet sich nativ mit dem Keycloak-User an:

| GUI | URL |
|---|---|
| Nestling | <http://127.0.0.1:8080> |
| Grafana | <http://127.0.0.1:8081> |
| Jaeger | <http://127.0.0.1:8082> |
| Prometheus | <http://127.0.0.1:8083> |
| RustFS-Konsole | <http://127.0.0.1:8084/rustfs/console/> |

Dann <http://127.0.0.1:8080> öffnen (Keycloak-Login) und einen Job anlegen. Das Modell muss
Tool-Calling unterstützen, weil goose die Developer-Extension nutzt.

## Nutzung

### Oberfläche

- **Neuer Auftrag:** Textfeld, Sandbox-Auswahl und optional Dateien.
- **Jobliste:** Status, Grafana- und Trace-Link pro Job.
- **Jobdetails:** Live-Transkript, Eingaben, finale Antwort, Ergebnisdateien, Abbruch.
- **Live-Transkript:** direkt auf der Job-Seite, pro Job ein eigener Stream.
- **Grafana-Logs:** öffnet das archivierte Transkript (7 Tage) in Grafana.
- **Trace:** öffnet den Job-Trace im Grafana-Dashboard `Nestling Trace`.

### API

`POST /api/jobs` erwartet `multipart/form-data`:

```sh
curl -X POST http://127.0.0.1:8090/api/jobs \
  -F 'instruction=Lies die Datei und fasse sie zusammen.' \
  -F 'files=@text.txt;type=text/plain'
```

Das optionale Feld `sandbox` wählt das Runner-Profil, z. B.
`-F 'sandbox=rea'`. Ohne Angabe gilt das Standard-Profil. Die Profile stehen
in `NESTLING_RUNNER_PROFILES`; die GUI zeigt sie als Auswahl.

Weitere Endpunkte:

| Methode | Pfad | Zweck |
|---|---|---|
| `GET` | `/api/jobs` | Jobs auflisten (`q`, `status`, `limit`, `offset`; max. 200) |
| `POST` | `/api/jobs` | Job anlegen |
| `GET` | `/api/jobs/{id}` | Jobdetails und Artefakte |
| `GET` | `/api/jobs/{id}/transcript` | Letzte 500 Transkript-Zeilen aus Loki |
| `POST` | `/api/jobs/{id}/cancel` | Abbruch anfordern |
| `GET` | `/api/jobs/{id}/artifacts/{artifact_id}` | Artefakt herunterladen |
| `GET` | `/healthz` | Liveness |
| `GET` | `/readyz` | Readiness inklusive DB und RustFS |
| `GET` | `/metrics` | Prometheus-Metriken der Jobverwaltung |

Die OpenAPI-Dokumentation ist unter <http://127.0.0.1:8080/docs> erreichbar (hinter dem Keycloak-Login).
Über den direkten App-Service (`svc/nestling-app`) entfällt das Login; er ist
nur für interne Aufrufe gedacht:

```sh
kubectl -n nestling port-forward svc/nestling-app 8090:8080
```

## Konfiguration

Alle Werte kommen aus Umgebungsvariablen. Die wichtigsten:

| Variable | Bedeutung |
|---|---|
| `NESTLING_POSTGRES_URL` | Postgres-Verbindung für Jobs und DBOS |
| `NESTLING_S3_ENDPOINT`, `NESTLING_S3_BUCKET` | RustFS/S3-Ziel |
| `NESTLING_S3_ACCESS_KEY`, `NESTLING_S3_SECRET_KEY` | S3-Zugang (Secret) |
| `NESTLING_MODEL_BASE_URL` | OpenAI-kompatibler Endpunkt (agentgateway) |
| `NESTLING_MODEL_ID` | Client-Modell-ID; muss zu `AgentgatewayModel.match.model` passen |
| `NESTLING_MODEL_CREDENTIAL_URI` | Nur für HTTPS-Credential-Injection |
| `NESTLING_RUNNER_TEMPLATE` | Standard-ActorTemplate (Fallback ohne Profile) |
| `NESTLING_RUNNER_IMAGE` | Standard-Runner-Image (Digest) |
| `NESTLING_RUNNER_PROFILES` | JSON-Array der wählbaren Sandbox-Profile |
| `NESTLING_DEFAULT_RUNNER_PROFILE` | Vorauswahl in GUI/API, Default `standard` |
| `NESTLING_JOB_CONCURRENCY` | Parallele Jobs, Default `2` |
| `NESTLING_JOB_TIMEOUT_SECONDS` | Laufzeitlimit, Default `900` |
| `NESTLING_LOKI_URL` | Loki-Push für das Transkript-Archiv; leer deaktiviert |
| `NESTLING_JOB_RETENTION_DAYS` | Aufbewahrung terminaler Jobs und Artefakte; `0` deaktiviert |
| `NESTLING_GRAFANA_URL` | Browser-URL für Logs- und Trace-Dashboard |
| `NESTLING_GRAFANA_TRACE_DASHBOARD` | Grafana-Dashboard für einen Job-Trace, Default `nestling-trace` |
| `NESTLING_OTLP_TRACES_URL` | OTLP-Endpunkt des Collectors |

Die vollständige Liste inklusive Datei- und Ausgabelimits steht in
[`nestling/config.py`](nestling/config.py) und
[`deploy/core/42-configmap.yaml`](deploy/core/42-configmap.yaml). Secrets gehören nicht
in die ConfigMap.

## Observability

| Dienst | URL | Hinweis |
|---|---|---|
| Grafana | <http://127.0.0.1:8081> | über Caddy, `admin` / `admin` |
| Prometheus | <http://127.0.0.1:8083> | über Caddy, `admin` / `admin` |
| Loki | <http://127.0.0.1:3100> | Logs-API (keine GUI), 7-Tage-Retention (PVC) |
| Jaeger | <http://127.0.0.1:8082> | Trace-Backend und UI über Caddy, 14-Tage-Retention (PVC) |

Grafana-Dashboards:

- **Agentgateway:** Requests, Latenz, Tokens, LLM-Traces aus Jaeger.
- **Substrate:** Worker-Zustände, Restore-Zeiten, Router-Fehler, API-Traces aus Jaeger.
- **Nestling Jobs:** Job-Traces aus Jaeger; Klick auf die Trace-ID öffnet den Trace in Grafana.
- **Nestling Trace:** einzelner Job-Trace per Trace-ID.
- **Nestling Logs:** archiviertes goose-Transkript und stderr, Job-Liste/Dropdown, 30-s-Refresh.

Alle Traces laufen über den OTel-Collector und werden ausschließlich in
**Jaeger** gespeichert. Derselbe Collector schickt Logs direkt an **Loki**;
der Grafana-Pod startet keinen eigenen Collector mehr. Grafana nutzt Jaeger als
Datenquelle (Suche, Trace-Ansicht, Service-Graph, Trace-zu-Logs nach Loki); die
Job-Seite verlinkt den Trace in das Dashboard **Nestling Trace**. Jaeger ist auf
**2.20.0** gepinnt: Grafanas Jaeger-Plugin fragt noch die v1-Query-API ab, die
Jaeger 2.21 entfernt hat. Sobald das Plugin die v3-API nutzt, kann der Pin
entfallen.

## Sicherheit und Betriebsgrenze

Nestling ist ein **internes Einzelbenutzersystem**. Die GUI läuft hinter
Caddy mit einem OIDC-Gate (Keycloak-Login; das mitgelieferte Keycloak ist
ein austauschbares Modul) und darf nicht öffentlich erreichbar sein; der
Zugriff erfolgt über Port-Forward oder einen bereits abgesicherten
internen Zugang. Der direkte App-Service `nestling-app` hat keine eigene
Anmeldung und ist nur für interne Aufrufe gedacht.

- Die Services sind `ClusterIP`; die GUI liegt hinter dem OIDC-Gate
  (Caddy + oauth2-proxy + Keycloak). Es gibt keinen Ingress und keine Mandanten.
- Mutierende Browser-Anfragen mit fremder `Origin` bzw. `Sec-Fetch-Site`
  werden abgewiesen; Requests ohne Browser-Metadaten von CLI-Clients bleiben
  möglich.
- Die MicroVM erhält keine Storage-, DB- oder Kubernetes-Credentials.
- Der Provider-Key (im Beispiel OpenRouter) liegt nur im Secret
  `agentgateway-system/openrouter-api-key`.
- Die Sandbox erreicht ausschließlich agentgateway. Jeder Modellaufruf trägt
  ein vom Egress-Gateway eingesetztes, signiertes Actor-JWT; ohne gültiges
  Token antwortet agentgateway mit `401`.
- Grafana (Keycloak-Login, anonymes Lesen), Loki und die übrigen Observability-Dienste sind
  nicht gehärtet und nur für die Dev-Umgebung gedacht.
- Prompts, Tool-Argumente und Dateiinhalte können über das Modell den
  Vertrauensbereich verlassen. Keine vertraulichen Daten ohne Prüfung
  hochladen.

## Tests

Die [Befehle für Tests und Lint](DEPLOYMENT.md#tests-und-lint) verwenden
einen temporären PostgreSQL-Container. Abgedeckt sind unter
anderem Validierung, Zustandsübergänge, End-to-End mit Fake-Substrate und
Fake-Goose, Timeout, Abbruch, Cleanup, Egress-Policy, `stream-json`-Parsing,
Loki-Batching, Deployment-Konsistenz und die UI.

## Repository

```text
docker/       app.Dockerfile und runner.Dockerfile
nestling/     FastAPI, DBOS-Workflow, Adapter, Persistenz, Telemetrie
runner/       HTTP-Runner und goose-Adapter (läuft in der MicroVM)
deploy/       core/, substrate/, agentgateway/, observability/, examples/
docs/         Betriebs- und Air-Gap-Anleitung
tests/        Unit-, API-, Deployment- und Telemetrie-Tests; support/ für Doubles
substrate/    Lokaler Substrate-Checkout (gitignored)
```

## Bekannte Einschränkungen

- Modell/Provider sind Deployment-Konfiguration: Das Beispiel nutzt
  OpenRouter mit `google/gemini-2.5-flash-lite`. Ein anderes Modell oder ein
  anderer Provider braucht ein passendes `AgentgatewayModel` und
  `NESTLING_MODEL_ID`; der App-Code bleibt provider-agnostisch.
- agentgateway muss laufen; ohne Gateway schlagen Jobs fehl.
- Die agentgateway-JWT-Policy enthält den öffentlichen JWKS des
  Substrate-IdP als Inline-Snapshot; der CronJob `agentgateway-jwks-sync`
  hält ihn stündlich aktuell (nach einer Rotation sofort auslösbar). Ältere
  Runner-Templates ohne den
  Actor-Platzhalter bekommen unter `Strict` `401`; der Betrieb bleibt
  `Strict`, ein Rollback braucht ein kompatibles Runner-Image.
- Genau eine App-Replica, weil der Cleanup-Reaper nicht doppelt laufen darf.
  Mehr Replicas brauchen Leader-Election oder einen separaten Reaper.
- Zwei Jobs gleichzeitig; weitere warten in der Queue. Die UI zeigt maximal
  200 Jobs.
- Keine automatische Wiederholung fehlgeschlagener Agentenläufe und keine
  Bewertung der Antwortqualität.
- Der Grafana-LGTM-Pod nutzt das PVC `lgtm-data` (10 GiB, `local-path`).
  Logs und Metriken überleben Pod-Neustarts. Retention: Loki 7 Tage,
  Prometheus 15 Tage. Jaeger speichert Traces auf dem PVC `jaeger-data`
  (5 GiB) mit 14 Tagen Retention. Es gibt kein Backup; bei Verlust des
  kind-Nodes ist die Telemetrie weg. Die Jobdaten liegen unabhängig davon in
  PostgreSQL (`nestling`) und RustFS (`ate-system`).
- goose ist mit ca. 204 MB im Standard-Runner-Image enthalten; der erste Pull
  ist entsprechend groß.
- Das optionale REA-Image ist mehrere GiB groß und braucht einen eigenen
  WorkerPool mit 2 CPU und 5 GiB pro Worker. Der Standard-Runner bleibt klein.
- Tool-Calling ist Pflicht; Modelle ohne Function-Calling funktionieren nicht.
- Internet ist für agentgateway nötig (TLS zum konfigurierten Provider, im
  Beispiel OpenRouter).

## Dokumentation

- [Betriebsanleitung](docs/OPERATIONS.md) – Build, Deployment, Secrets,
  Tracing, Logs, Fehlerdiagnose.
- [Air-gapped Installation](docs/AIRGAPPED.md) – Images spiegeln, Bundle
  schnüren und Nestling in einem Cluster ohne Internet installieren.
- [Manuelles Deployment](DEPLOYMENT.md) – Reihenfolge und was mit
  `kubectl apply` vs. `kubectl ate` angewendet wird.

## Lizenz

Siehe [LICENSE](LICENSE).
