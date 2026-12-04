# Air-gapped Installation

Diese Anleitung beschreibt, wie Nestling **zusammen mit Agent Substrate** in
einem Kubernetes-Cluster ohne Internetzugang installiert wird. Auf dem
Internet-PC wird ein vollständiges Bundle gebaut; im Air-Gap-Cluster werden
nur noch Images, Manifeste und die vorab geladenen MicroVM-Assets verwendet.
Kubernetes, die MicroVM-Laufzeit (Kata + Cloud Hypervisor) und die
Registry-Infrastruktur sind Plattform-Voraussetzungen.

> **Wichtig: Modellendpunkt**
>
> Ein wirklich air-gapped Cluster kann **OpenRouter nicht erreichen**. Das
> ausgelieferte `deploy/agentgateway/10-openrouter.yaml` ist nur ein Beispiel.
> Für den Air-Gap-Betrieb brauchst du einen **internen OpenAI-kompatiblen
> Modellendpunkt** (z. B. vLLM, Ollama oder ein interner LLM-Gateway).
> agentgateway spricht mit diesem Endpunkt; die Sandbox spricht weiterhin nur
> mit agentgateway.

> **Wichtig: MicroVM-Assets**
>
> Agent Substrate lädt die Kata-/Cloud-Hypervisor-Assets normalerweise von
> GitHub. Im Air-Gap geht das nicht. Die Anleitung bündelt deshalb
> `substrate/bin/microvm-assets` mit. Der getestete, vollständig offline
> funktionierende Pfad ist **kind** (RustFS im Cluster). Bei einem generischen
> Cluster erwartet der Substrate-Installer für MicroVM-Assets GCS; siehe
> [Variante B](#variante-b-generischer-kubernetes-cluster).

## Was im Bundle liegt – und was nicht

Im Bundle liegen:

- **fertige Binaries**: `kubectl-ate`, `ate-setup`
- **Quellarchive**: Nestling und Substrate (für Manifeste, nicht zum Kompilieren)
- **alle Images** als OCI-Archive oder bereits in der internen Registry
- **MicroVM-Assets**: Kata-Kernel, Rootfs, Cloud Hypervisor, virtiofsd
- **Charts und CRDs**: Agentgateway, Gateway API
- `SHA256SUMS`

Im Air-Gap wird **nicht** kompiliert und **nicht** von GitHub geladen. Der
Substrate-Quellcode dient nur dazu, dass `ate-setup` seine Manifeste findet.
Das `ate-setup`-Binary ist vorher auf dem Internet-PC gebaut worden.

`ate-setup`-Binary, Substrate-Quellarchiv und Substrate-Images müssen aus
**demselben** Substrate-Stand stammen. Sonst passen Manifeste und Images
nicht zusammen.

Nicht im Bundle sind Plattform-Werkzeuge, die du vorher installierst oder
mitnimmst:

- Kubernetes, Container-Runtime, `kubectl`
- `helm`, `skopeo`, `openssl`
- bei kind: das `kind`-Binary und das `kindest/node`-Image
- die interne Registry und der interne Modellendpunkt

Der einzige Punkt, an dem Agent Substrate normalerweise noch GitHub anfasst,
sind die MicroVM-Assets. Genau deshalb liegen sie unter
`substrate/bin/microvm-assets` im Bundle. Fehlen sie, lädt `ate-setup` sie von
GitHub nach – im Air-Gap schlägt das fehl.

## Überblick

```text
Internet-PC                          Air-gapped Cluster
────────────                         ─────────────────
Repo + Substrate-Checkout
  ├─ App-Image bauen
  ├─ Runner-Image bauen
  ├─ kubectl-ate bauen
  ├─ Agentgateway/Substrate-Images spiegeln
  └─ Charts + Manifeste bündeln
        │
        └── Transfer (USB, Jump Host, OCI-Bundle)
                                      │
                                      ├─ Images in interne Registry pushen
                                      ├─ Image-Referenzen anpassen
                                      ├─ Substrate/agentgateway installieren
                                      ├─ Nestling installieren
                                      └─ Smoke-Test
```

## 1. Voraussetzungen

### Internet-PC

- Git, Docker/Buildx, `skopeo` oder `crane`, `helm`, `kubectl`
- Go (für `kubectl-ate` und ggf. Substrate)
- Zugriff auf die interne Registry **oder** ein Transfermedium
- Optional: ein Referenz-Cluster, von dem sich die exakten Substrate-Images
  ablesen lassen

### Air-gapped Cluster

- Kubernetes mit `kubectl`
- `helm` für die Agentgateway-Charts
- `skopeo` zum Laden der OCI-Archive (oder eine Registry, die die Archive direkt aufnimmt)
- `openssl` für die Secrets
- Für Variante A: `kind` und Docker auf der Air-Gap-Seite
- Agent Substrate: wird in Abschnitt 7 aus dem Bundle installiert
- Gateway API CRDs + agentgateway
- MicroVM-Sandbox (Kata/Cloud Hypervisor) und Worker-Pool
- Interne Registry, die von den Nodes und von `atelet` erreichbar ist
- Interner Modellendpunkt, der von agentgateway erreichbar ist

## 2. Image-Inventar

Diese Images werden für den aktuellen Nestling-Stack benötigt. Digests sind
Beispiele aus dem getesteten Stand; für Air-Gap bitte die Digests aus deinem
eigenen Build/Spiegel verwenden.

### Nestling

| Zweck | Image |
|---|---|
| App | `localhost:5001/nestling-app@sha256:4affe304…` |
| Runner (Standard) | `localhost:5001/nestling-runner@sha256:fba3b721…` |
| Runner (REA, optional) | `localhost:5001/nestling-runner-rea@sha256:…` (mehrere GiB) |
| bao-credprovider | `localhost:5001/bao-credprovider@sha256:…` (selbst gebaut) |
| Grafana LGTM | `grafana/otel-lgtm:0.41.2@sha256:79dbbe04…` |

### Agentgateway

| Zweck | Image |
|---|---|
| Controller | `cr.agentgateway.dev/controller:v1.7.0` |
| Proxy | `cr.agentgateway.dev/agentgateway:v1.7.0` |

Die Charts sind:

- `oci://cr.agentgateway.dev/charts/agentgateway-crds` Version `v1.7.0`
- `oci://cr.agentgateway.dev/charts/agentgateway` Version `v1.7.0`

### Agent Substrate

Ein Release veröffentlicht diese Images unter
`ghcr.io/agent-substrate/substrate/<name>:<tag>`:

| Zweck | Image-Name |
|---|---|
| API-Server | `ateapi` |
| Controller | `atecontroller` |
| IdP | `ate-idp-server` |
| Node-Agent | `atelet` |
| Datenplane | `atenet` |
| Datenplane (Envoy) | `envoy-dataplane` |
| MicroVM-Worker | `ateworker-microvm` |
| gVisor-Worker (nicht benötigt) | `ateworker-gvisor` |
| Credential-Provider | `kubernetes-secrets` |
| Object-Store-Plugin | `objectstore-plugin` |
| Pod-Zertifikate | `podcertcontroller` |

Nestling braucht den **MicroVM-Pfad**. Der gVisor-Worker ist nur im
Release-Set, nicht für Nestling.

### Drittanbieter

| Zweck | Image |
|---|---|
| PostgreSQL (eigenes Deployment, `deploy/infra`) | `postgres:18@sha256:64c8b0d3…` (Debian; enthält openssl für den TLS-Init) |
| RustFS (Substrate + Nestling-Bucket) | `rustfs/rustfs:1.0.3@sha256:9ca95595…` |
| RustFS-IAM-Job (Nestling) | `rustfs/rc:v0.1.38@sha256:3c080aff…` |
| JWKS-Sync-Job (Nestling) | `alpine/k8s:1.37.0@sha256:b421c2e9…` |
| OpenBao | `openbao/openbao:2.7.3@sha256:ba4b133e…` |
| Keycloak (SSO, optional) | `quay.io/keycloak/keycloak:26.8.2@sha256:7e66a96e…` |
| oauth2-proxy (SSO-Gate) | `quay.io/oauth2-proxy/oauth2-proxy:v7.15.6@sha256:c3415e8…` |
| OpenTelemetry Collector | `otel/opentelemetry-collector-contrib:0.163.2@sha256:7f22d2a6…` |
| Jaeger (Substrate) | `jaegertracing/jaeger:2.22.0@sha256:836b967b…` |
| Jaeger (Nestling, Grafana-API) | `jaegertracing/jaeger:2.20.0@sha256:46a88626…` |
| Prometheus (falls nicht deaktiviert) | `prom/prometheus:v3.15.1@sha256:fa330227…` |
| RustFS-Bucket-Init | `amazon/aws-cli:2.38.5@sha256:c8156a0e…` |
| Grafana LGTM | `grafana/otel-lgtm:0.41.2@sha256:79dbbe04…` |
| Caddy (GUI-Proxy) | `caddy:2.10.2-alpine@sha256:4c6e91c6…` |
| kind-Node (nur wenn kind neu erstellt wird) | `kindest/node:<version>` |

Diese Images werden in den Substrate-Manifesten teilweise mit **literalen
Namen** referenziert. Spiegle sie deshalb unter demselben Pfad in die interne
Registry und konfiguriere containerd-Mirrors, oder lade sie bei kind direkt in
die Nodes. Details unter
[Registry und Image-Namen](#52-registry-authentifizierung-und-image-namen).

Auf einem Referenz-Cluster alle tatsächlich verwendeten Images auflisten:

```sh
kubectl get pods -A -o jsonpath='
  {range .items[*]}
    {range .spec.initContainers[*]}{.image}{"\n"}{end}
    {range .spec.containers[*]}{.image}{"\n"}{end}
  {end}' | sort -u
```

Die Demo-Images (`ate-demo-counter`, `ateworker-gvisor`, …) braucht Nestling
nicht.

## 3. Auf dem Internet-PC bauen

### 3.1 Repo und Substrate vorbereiten

```sh
export SRC=$HOME/src/Nestling
export SUBSTRATE=$SRC/substrate
export REGISTRY=registry.airgap.local
export BUNDLE=$HOME/nestling-airgap

git clone https://github.com/oldgitcat/Nestling.git "$SRC"
git clone https://github.com/agent-substrate/substrate.git "$SUBSTRATE"
cd "$SRC"
git checkout main
# Im Substrate-Checkout den Stand auswählen, der zum Zielcluster passt:
# git -C "$SUBSTRATE" checkout <tag-oder-commit>
mkdir -p "$BUNDLE"/{images,charts,manifests,bin}
```

`substrate/` ist im Nestling-Repo gitignored; der separate Checkout bleibt
außerhalb des Nestling-Commits. 

### 3.2 `kubectl-ate` und `ate-setup` bauen

```sh
mkdir -p "$SRC/bin"
(cd "$SUBSTRATE" && CGO_ENABLED=0 go build -o "$SRC/bin/kubectl-ate" ./cmd/kubectl-ate)
(cd "$SUBSTRATE" && CGO_ENABLED=0 go build -o "$SRC/bin/ate-setup" ./cmd/ate-setup)
cp "$SRC/bin/kubectl-ate" "$SRC/bin/ate-setup" "$BUNDLE/bin/"
chmod +x "$BUNDLE/bin/kubectl-ate" "$BUNDLE/bin/ate-setup"
```

`kubectl-ate` wird für den App-Build benötigt und ist später im App-Image
enthalten. `ate-setup` brauchst du auf der Air-Gap-Seite für die
Substrate-Installation; es muss dort nicht heruntergeladen werden. Alle
Go-Module und Build-Abhängigkeiten werden hier auf dem Internet-PC aufgelöst;
die Binaries sind danach eigenständig.

### 3.3 App- und Runner-Image bauen

Wenn die interne Registry vom Internet-PC erreichbar ist, dort direkt bauen
und pushen:

```sh
cd "$SRC"
docker build -f docker/app.Dockerfile -t "$REGISTRY/nestling/nestling-app:airgap" .
docker push "$REGISTRY/nestling/nestling-app:airgap"
docker build -f docker/runner.Dockerfile --build-arg GOOSE_VERSION=1.60.2 \
  -t "$REGISTRY/nestling/nestling-runner:airgap" runner/
docker push "$REGISTRY/nestling/nestling-runner:airgap"
docker build -f docker/credprovider.Dockerfile \
  -t "$REGISTRY/nestling/bao-credprovider:airgap" .
docker push "$REGISTRY/nestling/bao-credprovider:airgap"
```

Ohne Registry-Zugriff lokal bauen und als Tar mitnehmen:

```sh
docker build -f docker/app.Dockerfile -t localhost:5001/nestling-app:airgap .
docker build -f docker/runner.Dockerfile --build-arg GOOSE_VERSION=1.60.2 \
  -t localhost:5001/nestling-runner:airgap runner/
docker build -f docker/credprovider.Dockerfile -t localhost:5001/bao-credprovider:airgap .

docker save -o "$BUNDLE/images/nestling-images.tar" \
  localhost:5001/nestling-app:airgap \
  localhost:5001/nestling-runner:airgap \
  localhost:5001/bao-credprovider:airgap
```

Wenn die Registry erreichbar ist, kannst du auch lokal bauen, taggen, pushen
und dir die Digests notieren:

```sh
docker tag localhost:5001/nestling-app:airgap "$REGISTRY/nestling/nestling-app:airgap"
docker tag localhost:5001/nestling-runner:airgap "$REGISTRY/nestling/nestling-runner:airgap"
docker push "$REGISTRY/nestling/nestling-app:airgap"
docker push "$REGISTRY/nestling/nestling-runner:airgap"
docker inspect --format='{{index .RepoDigests 0}}' "$REGISTRY/nestling/nestling-app:airgap"
docker inspect --format='{{index .RepoDigests 0}}' "$REGISTRY/nestling/nestling-runner:airgap"
```

### 3.4 Drittanbieter- und Agentgateway-Images spiegeln

Mit `skopeo` in ein OCI-Archiv (für Transfer) oder direkt in die interne
Registry:

```sh
mirror() {
  src=$1
  dst=$2
  skopeo copy --all "docker://$src" "oci-archive:$BUNDLE/images/$dst.tar"
}

mirror docker.io/library/postgres:18 postgres-18
mirror docker.io/rustfs/rustfs:1.0.3 rustfs-1.0.3
mirror docker.io/rustfs/rc:v0.1.38 rustfs-rc-0.1.38
mirror docker.io/alpine/k8s:1.37.0 alpine-k8s-1.37.0
mirror docker.io/openbao/openbao:2.7.3 openbao-2.7.3
mirror quay.io/keycloak/keycloak:26.8.2 keycloak-26.8.2
mirror quay.io/oauth2-proxy/oauth2-proxy:v7.15.6 oauth2-proxy-v7.15.6
mirror docker.io/otel/opentelemetry-collector-contrib:0.163.2 otel-collector-0.163.2
mirror docker.io/jaegertracing/jaeger:2.22.0 jaeger-2.22.0
mirror docker.io/jaegertracing/jaeger:2.20.0 jaeger-2.20.0
mirror docker.io/prom/prometheus:v3.15.1 prometheus-v3.15.1
mirror docker.io/amazon/aws-cli:2.38.5 aws-cli-2.38.5
mirror docker.io/grafana/otel-lgtm:0.41.2 otel-lgtm-0.41.2
mirror docker.io/library/caddy:2.10.2-alpine caddy-2.10.2-alpine
mirror cr.agentgateway.dev/controller:v1.7.0 agentgateway-controller-v1.7.0
mirror cr.agentgateway.dev/agentgateway:v1.7.0 agentgateway-proxy-v1.7.0

# Nur wenn auf der Air-Gap-Seite ein kind-Cluster neu erstellt wird:
# mirror docker.io/kindest/node:<version> kindest-node-<version>
```

Wenn die interne Registry erreichbar ist, direkt `docker://$REGISTRY/...` als
Ziel verwenden.

### 3.5 Agent Substrate bündeln

Substrate ist **nicht** im Nestling-Repo enthalten. Nimm den Substrate-Checkout
mit, aus dem du auch `kubectl-ate` und `ate-setup` gebaut hast:

```sh
git -C "$SUBSTRATE" archive --format=tar.gz \
  --output="$BUNDLE/substrate-src.tar.gz" HEAD
```

`git archive` nimmt nur den committeten Stand. Hat dein Checkout lokale
Änderungen, stattdessen:

```sh
tar -C "$SUBSTRATE" --exclude=.git --exclude=bin/microvm-assets \
  -czf "$BUNDLE/substrate-src.tar.gz" .
```

`ate-setup` liest seine Manifeste relativ zum Repo-Root (`go.mod`). Das Archiv
enthält `go.mod`, `manifests/` und `hack/`; das genügt für die Installation.

Die MicroVM-Assets (Kata-Kernel, Rootfs, Cloud Hypervisor, virtiofsd) müssen
ebenfalls mit. Wenn dein Checkout sie schon enthält:

```sh
cp -a "$SUBSTRATE/bin/microvm-assets" "$BUNDLE/microvm-assets"
```

Falls `bin/microvm-assets` fehlt, einmal auf einem internetfähigen
Referenz-Cluster installieren; dabei legt `ate-setup` die Assets unter
`substrate/bin/microvm-assets` ab:

```sh
cd "$SUBSTRATE"
"$SRC/bin/ate-setup" deploy ate-system --kind
```

#### Substrate-Images

Variante A: offizielles Release spiegeln (Tag aus deiner Substrate-Version).
Nur verwenden, wenn dein Checkout zu diesem Release-Tag passt:

```sh
SUBSTRATE_TAG=v1.0.1
for img in ate-idp-server ateapi atecontroller atelet atenet \
  ateworker-gvisor ateworker-microvm kubernetes-secrets \
  objectstore-plugin podcertcontroller envoy-dataplane; do
  skopeo copy --all \
    "docker://ghcr.io/agent-substrate/substrate/$img:$SUBSTRATE_TAG" \
    "oci-archive:$BUNDLE/images/substrate-$img-$SUBSTRATE_TAG.tar"
done
```

Variante B: aus dem eigenen Checkout bauen und direkt in die interne Registry
pushen (geeignet, wenn die Registry vom Internet-PC erreichbar ist):

```sh
cd "$SUBSTRATE"
VERSION=v1.0.1-airgap KO_DEFAULT_PLATFORMS=linux/amd64 \
  go run ./cmd/ate-setup publish release-images \
  --ko-docker-repo "$REGISTRY/substrate"
```

Für arm64-Knoten `KO_DEFAULT_PLATFORMS=linux/arm64` setzen; für gemischte
Cluster beide Architekturen, was einen Buildx-Builder mit Multi-Arch-Support
voraussetzt.

Ohne erreichbare Registry einen lokalen Registry-Container auf dem Internet-PC
verwenden und von dort in OCI-Archive spiegeln:

```sh
docker run -d --rm -p 5000:5000 --name airgap-registry registry:2

cd "$SUBSTRATE"
VERSION=v1.0.1-airgap KO_DEFAULT_PLATFORMS=linux/amd64 \
  go run ./cmd/ate-setup publish release-images \
  --ko-docker-repo localhost:5000/substrate

TAG=v1.0.1-airgap
for img in ate-idp-server ateapi atecontroller atelet atenet \
  ateworker-gvisor ateworker-microvm kubernetes-secrets \
  objectstore-plugin podcertcontroller envoy-dataplane; do
  skopeo copy --all "docker://localhost:5000/substrate/$img:$TAG" \
    "oci-archive:$BUNDLE/images/substrate-$img-$TAG.tar"
done
```

> Der `VERSION`-Wert muss die Form `vMAJOR.MINOR.PATCH` oder
> `vMAJOR.MINOR.PATCH-PRERELEASE` haben. `v1.0.1-airgap` ist gültig.

### 3.6 Charts und Manifeste bündeln

Gateway-API-CRDs (Version aus deinem Referenz-Cluster) mitnehmen:

```sh
curl -fsSL \
  https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.6.3/standard-install.yaml \
  -o "$BUNDLE/manifests/gateway-api.yaml"
```

agentgateway-Charts:

```sh
helm pull oci://cr.agentgateway.dev/charts/agentgateway-crds \
  --version v1.7.0 --destination "$BUNDLE/charts"
helm pull oci://cr.agentgateway.dev/charts/agentgateway \
  --version v1.7.0 --destination "$BUNDLE/charts"
```

Die Image-Referenzen der Charts prüfen und ggf. weitere Images spiegeln:

```sh
helm template agentgateway "$BUNDLE/charts/agentgateway-v1.7.0.tgz" \
  -n agentgateway-system | grep -E 'image:'
```

Repo-Stand als Archiv:

```sh
git archive --format=tar.gz --output="$BUNDLE/nestling-src.tar.gz" main
```

Zusätzlich kopieren:

- `deploy/` (oder das Quellarchiv reicht)
- `DEPLOYMENT.md`, `docs/AIRGAPPED.md`
- deine angepasste `AgentgatewayModel`-Datei für den internen Modellendpunkt

### 3.7 Prüfsummen

```sh
cd "$BUNDLE"
find . -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
sha256sum -c SHA256SUMS
```

## 4. Transfer in die Air-Gap-Umgebung

Übertrage den kompletten `$BUNDLE` per USB, Jump Host oder einem genehmigten
OCI-Transferweg. Auf der Air-Gap-Seite zuerst prüfen:

```sh
export BUNDLE=/path/to/nestling-airgap
cd "$BUNDLE"
sha256sum -c SHA256SUMS
```

## 5. Auf der Air-Gap-Seite: Images bereitstellen

### 5.1 In die interne Registry pushen

Alle Images landen unter festen Pfaden; dieselben Pfade werden in Abschnitt 6
in die Manifeste geschrieben. Bei einer HTTP-Registry (z. B. kind
`localhost:5001`) `--dest-tls-verify=false` ergänzen.

```sh
export REGISTRY=registry.airgap.local
export BUNDLE=/path/to/nestling-airgap
TLS=--dest-tls-verify=false        # bei HTTPS-Registry leer lassen

copy() {
  skopeo copy --all $TLS "oci-archive:$BUNDLE/images/$1.tar" \
    "docker://$REGISTRY/$2"
}

# Drittanbieter
copy postgres-18 library/postgres:18
copy rustfs-1.0.3 library/rustfs:1.0.3
copy rustfs-rc-0.1.38 rustfs/rc:v0.1.38
copy alpine-k8s-1.37.0 alpine/k8s:1.37.0
copy openbao-2.7.3 library/openbao:2.7.3
copy keycloak-26.8.2 keycloak/keycloak:26.8.2
copy oauth2-proxy-v7.15.6 oauth2-proxy/oauth2-proxy:v7.15.6
copy otel-collector-0.163.2 otel/opentelemetry-collector-contrib:0.163.2
copy jaeger-2.22.0 jaegertracing/jaeger:2.22.0
copy jaeger-2.20.0 jaegertracing/jaeger:2.20.0
copy prometheus-v3.15.1 prom/prometheus:v3.15.1
copy aws-cli-2.38.5 amazon/aws-cli:2.38.5
copy otel-lgtm-0.41.2 grafana/otel-lgtm:0.41.2
copy caddy-2.10.2-alpine library/caddy:2.10.2-alpine

# agentgateway
copy agentgateway-controller-v1.7.0 agentgateway/controller:v1.7.0
copy agentgateway-proxy-v1.7.0 agentgateway/agentgateway:v1.7.0

# Agent Substrate
SUBSTRATE_TAG=v1.0.1            # oder v1.0.1-airgap aus dem Eigenbau
for img in ate-idp-server ateapi atecontroller atelet atenet \
  ateworker-gvisor ateworker-microvm kubernetes-secrets \
  objectstore-plugin podcertcontroller envoy-dataplane; do
  copy "substrate-$img-$SUBSTRATE_TAG" "substrate/$img:$SUBSTRATE_TAG"
done
```

Wenn du die Substrate-Images in Abschnitt 3.5 Variante B bereits direkt in
`$REGISTRY/substrate` gepusht hast, diesen Block überspringen und
`SUBSTRATE_TAG` in Abschnitt 7.1 entsprechend setzen.

Für die Nestling-Images:

```sh
docker load -i "$BUNDLE/images/nestling-images.tar"
docker tag localhost:5001/nestling-app:airgap "$REGISTRY/nestling/nestling-app:airgap"
docker tag localhost:5001/nestling-runner:airgap "$REGISTRY/nestling/nestling-runner:airgap"
docker push "$REGISTRY/nestling/nestling-app:airgap"
docker push "$REGISTRY/nestling/nestling-runner:airgap"
```

Die Digests notieren:

```sh
docker inspect --format='{{index .RepoDigests 0}}' "$REGISTRY/nestling/nestling-app:airgap"
docker inspect --format='{{index .RepoDigests 0}}' "$REGISTRY/nestling/nestling-runner:airgap"
```

### 5.2 Registry-Authentifizierung und Image-Namen

- Die Nestling-Deployments können `imagePullSecrets` verwenden.
- `WorkerPool` und `ActorTemplate` haben kein eigenes `imagePullSecrets`-Feld.
  Die Worker-Nodes bzw. `atelet`/containerd müssen die Runner- und
  Worker-Images ziehen können. Am einfachsten ist eine interne Registry ohne
  Auth oder node-weite Registry-Credentials.
- Alle Images werden in diesem Leitfaden unter Pfaden wie
  `$REGISTRY/library/postgres`, `$REGISTRY/nestling/...` und
  `$REGISTRY/substrate/...` abgelegt. Die Manifeste werden in Abschnitt 6
  entsprechend gepatcht; containerd-Mirrors sind dann nicht nötig.
- Wenn du stattdessen containerd-Mirrors verwendest, müssen die Bilder unter
  demselben Pfad wie upstream liegen (`docker.io/library/postgres` →
  `$REGISTRY/library/postgres` usw.). Für `cr.agentgateway.dev` ist das wegen
  der abweichenden Pfade in Substrate und Nestling fehleranfällig; patch die
  Manifeste lieber direkt.
- Bei **kind** ersetzt `atelet` `localhost:<port>` fest durch
  `kind-registry:5000`. Verwende deshalb entweder die Standard-kind-Registry
  (`localhost:5001`, Container `kind-registry`) oder einen echten DNS-Namen
  wie `registry.airgap.local`. Ein beliebiger Port wie `localhost:5002`
  funktioniert für Actor-Images nicht.

## 6. Manifeste anpassen

Arbeite auf der Air-Gap-Seite in den entpackten Quellarchiven:

```sh
export BASE=/opt/nestling-airgap
export NESTLING=$BASE/nestling
export SUBSTRATE=$BASE/substrate
export REGISTRY=registry.airgap.local

mkdir -p "$NESTLING" "$SUBSTRATE"
tar -xzf "$BUNDLE/nestling-src.tar.gz" -C "$NESTLING"
tar -xzf "$BUNDLE/substrate-src.tar.gz" -C "$SUBSTRATE"
mkdir -p "$SUBSTRATE/bin"
cp -a "$BUNDLE/microvm-assets" "$SUBSTRATE/bin/"
```

`$SUBSTRATE/bin` muss vor dem Kopieren existieren. Sonst legt `cp -a` den
Ordner `bin` selbst als Kopie von `microvm-assets` an, und `ate-setup` findet
die Assets nicht.

### 6.1 Nestling

Alle `localhost:5001`-Referenzen müssen auf die interne Registry zeigen.
Digests aus deinem Push einsetzen:

```sh
cd "$NESTLING"

# App
sed -i "s#localhost:5001/nestling-app@sha256:[0-9a-f]*#$REGISTRY/nestling/nestling-app@sha256:<APP_DIGEST>#" \
  deploy/core/44-app.yaml

# Runner in ConfigMap und ActorTemplates
sed -i "s#localhost:5001/nestling-runner@sha256:[0-9a-f]*#$REGISTRY/nestling/nestling-runner@sha256:<RUNNER_DIGEST>#" \
  deploy/core/42-configmap.yaml deploy/substrate/20-runner-template.yaml \
  deploy/substrate/20-runner-template.previous.yaml
sed -i "s#localhost:5001/nestling-runner-rea@sha256:[0-9a-f]*#$REGISTRY/nestling/nestling-runner-rea@sha256:<REA_RUNNER_DIGEST>#" \
  deploy/core/42-configmap.yaml deploy/substrate/20-runner-template.rea.yaml

# WorkerPools
sed -i "s#ghcr.io/agent-substrate/substrate/ateworker-microvm@sha256:[0-9a-f]*#$REGISTRY/substrate/ateworker-microvm@sha256:<WORKER_DIGEST>#" \
  deploy/substrate/10-worker-pool.yaml deploy/substrate/11-worker-pool-rea.yaml

# Nestling-Drittanbieter
sed -i "s#localhost:5001/bao-credprovider@sha256:[0-9a-f]*#$REGISTRY/nestling/bao-credprovider@sha256:<CREDPROVIDER_DIGEST>#" \
  deploy/bao/20-credprovider.yaml
sed -i "s#postgres:18@sha256:[0-9a-f]*#$REGISTRY/library/postgres:18@sha256:<POSTGRES_DIGEST>#g" \
  deploy/infra/00-postgres.yaml
sed -i "s#rustfs/rc:v0.1.38@sha256:[0-9a-f]*#$REGISTRY/rustfs/rc:v0.1.38@sha256:<RC_DIGEST>#" \
  deploy/substrate/42-rustfs-iam.yaml
sed -i "s#alpine/k8s:1.37.0@sha256:[0-9a-f]*#$REGISTRY/alpine/k8s:1.37.0@sha256:<K8S_DIGEST>#" \
  deploy/agentgateway/30-jwks-sync.yaml
sed -i "s#openbao/openbao:2.7.3@sha256:[0-9a-f]*#$REGISTRY/library/openbao:2.7.3@sha256:<OPENBAO_DIGEST>#" \
  deploy/bao/00-openbao.yaml
sed -i "s#quay.io/keycloak/keycloak:26.8.2@sha256:[0-9a-f]*#$REGISTRY/keycloak/keycloak:26.8.2@sha256:<KEYCLOAK_DIGEST>#" \
  deploy/keycloak/00-keycloak.yaml
sed -i "s#quay.io/oauth2-proxy/oauth2-proxy:v7.15.6@sha256:[0-9a-f]*#$REGISTRY/oauth2-proxy/oauth2-proxy:v7.15.6@sha256:<OAUTH2_DIGEST>#" \
  deploy/core/48-oauth2-proxy.yaml
sed -i "s#grafana/otel-lgtm:0.41.2@sha256:[0-9a-f]*#$REGISTRY/grafana/otel-lgtm:0.41.2@sha256:<LGTM_DIGEST>#" \
  deploy/observability/10-lgtm.yaml
sed -i "s#caddy:2.10.2-alpine@sha256:[0-9a-f]*#$REGISTRY/library/caddy:2.10.2-alpine@sha256:<CADDY_DIGEST>#" \
  deploy/core/47-caddy.yaml
```

### 6.2 Agent Substrate

Die Substrate-Manifeste enthalten literale Image-Referenzen. Ersetze sie durch
die Pfade aus Abschnitt 5.1; die Digests bleiben erhalten:

```sh
cd "$SUBSTRATE"

# Das gebündelte PostgreSQL wird mit gesetzten Connection-Strings nicht
# installiert; ein postgres-Image in den Substrate-Manifesten wird nicht
# gezogen.
sed -i "s#rustfs/rustfs:1.0.3@#$REGISTRY/library/rustfs:1.0.3@#g" \
  $(grep -Rl 'rustfs/rustfs:1.0.3@' manifests)
sed -i "s#otel/opentelemetry-collector-contrib:0.163.2@#$REGISTRY/otel/opentelemetry-collector-contrib:0.163.2@#g" \
  $(grep -Rl 'otel/opentelemetry-collector-contrib:0.163.2@' manifests)
sed -i "s#jaegertracing/jaeger:2.22.0@#$REGISTRY/jaegertracing/jaeger:2.22.0@#g" \
  $(grep -Rl 'jaegertracing/jaeger:2.22.0@' manifests)
sed -i "s#jaegertracing/jaeger:2.20.0@#$REGISTRY/jaegertracing/jaeger:2.20.0@#g" \
  $(grep -Rl 'jaegertracing/jaeger:2.20.0@' "$NESTLING/deploy")
sed -i "s#prom/prometheus:v3.15.1@#$REGISTRY/prom/prometheus:v3.15.1@#g" \
  $(grep -Rl 'prom/prometheus:v3.15.1@' manifests)
sed -i "s#amazon/aws-cli:2.38.5@#$REGISTRY/amazon/aws-cli:2.38.5@#g" \
  $(grep -Rl 'amazon/aws-cli:2.38.5@' manifests)
sed -i "s#cr.agentgateway.dev/agentgateway:v1.7.0@#$REGISTRY/agentgateway/agentgateway:v1.7.0@#g" \
  $(grep -Rl 'cr.agentgateway.dev/agentgateway:' manifests)
```

Prüfen:

```sh
grep -RIn 'localhost:5001\|ghcr.io/agent-substrate\|image: postgres:\|image: rustfs/\|image: jaegertracing/\|image: prom/\|image: amazon/\|image: otel/\|image: caddy:\|cr.agentgateway.dev' \
  "$NESTLING/deploy" "$SUBSTRATE/manifests"
```

Es sollten nur noch interne Registry-Referenzen übrig bleiben. Einzelne
Treffer in Kommentaren sind unkritisch.

**Digests prüfen:** Die Manifeste pinnen Images per `sha256`. Wenn der
Upstream-Tag inzwischen auf einen anderen Digest zeigt (z. B. bei
`postgres:18` in `deploy/infra`), bleibt der alte Digest im Manifest stehen
und der Pull schlägt mit `not found` fehl. Spiegle in diesem Fall exakt den
gepinnten Digest:

```sh
skopeo copy --all \
  "docker://docker.io/library/postgres@sha256:<PINNED_DIGEST>" \
  "docker://$REGISTRY/library/postgres:18"
```

Oder ersetze im `sed` auch den Digest durch den Wert aus
`skopeo inspect --format '{{.Digest}}' "docker://$REGISTRY/..."`.

## 7. Substrate und agentgateway installieren

### 7.1 Agent Substrate installieren

Voraussetzungen auf der Air-Gap-Seite:

- `$SUBSTRATE` enthält `go.mod`, `manifests/` und `bin/microvm-assets/`.
- `$BUNDLE/bin/ate-setup` ist vorhanden.
- Die interne Registry ist von dem Rechner erreichbar, auf dem `ate-setup`
  läuft.
- Bei kind: Docker ist vorhanden, und das Image `amazon/aws-cli:2.38.5` ist
  lokal geladen (das erledigt der Installer sonst per Pull).
- Nestlings eigenes PostgreSQL ist bereitgestellt und gebootstrapped
  (Abschnitt 9.1): Der Installer überspringt das gebündelte PostgreSQL und
  verbindet sich mit den beiden Connection-Strings unten als externe
  Datenbank.

`ate-setup` liest seine Manifeste relativ zum Repo-Root. Deshalb immer aus
`$SUBSTRATE` heraus starten.

#### Variante A: kind (vollständig offline)

```sh
# aws-cli für das Staging der MicroVM-Assets in Docker laden
skopeo copy --override-os linux --override-arch amd64 \
  "oci-archive:$BUNDLE/images/aws-cli-2.38.5.tar" \
  docker-daemon:amazon/aws-cli:2.38.5

cat > "$BASE/substrate-install.yaml" <<EOF
apiVersion: install.ate.dev/v1alpha1
kind: SubstrateInstall

namespace: ate-system
kindCluster:
  enabled: true
  name: kind          # an den lokalen kind-Cluster anpassen
atenet:
  dataplane: agentgateway
  egress:
    credentialProvider: '{"name":"k8s.io"}'
sandboxClasses: microvm
images:
  repo: $REGISTRY/substrate
  tag: v1.0.1
storage:
  bucketName: ate-snapshots
EOF

# Connection-String aus dem Secret (kein Flag, bewusst nur über die Umwelt;
# der Owner-Pool fällt auf denselben String zurück):
OWNER_PW=$(kubectl -n nestling get secret nestling-secrets \
  -o jsonpath='{.data.SUBSTRATE_DB_PASSWORD}' | base64 -d)
export ATE_API_POSTGRES_READ_WRITE_CONNECTION_STRING="postgresql://substrate_user:${OWNER_PW}@nestling-postgres.nestling.svc.cluster.local:5432/substrate?sslmode=require"
unset OWNER_PW

cd "$SUBSTRATE"
"$BUNDLE/bin/ate-setup" deploy ate-system \
  --config "$BASE/substrate-install.yaml"
```

Falls der kind-Cluster noch nicht existiert, zuerst offline anlegen
(`kindest/node`-Image vorher per `skopeo` in Docker laden):

```sh
skopeo copy --override-os linux --override-arch amd64 \
  "oci-archive:$BUNDLE/images/kindest-node-<version>.tar" \
  docker-daemon:kindest/node:<version>
kind create cluster --name kind --image kindest/node:<version>
```

`ate-setup` erkennt `bin/microvm-assets` am Stamp und lädt nichts von GitHub
nach. Anschließend werden die Assets in den cluster-internen RustFS-Bucket
gestaged.

#### Variante B: generischer Kubernetes-Cluster

```yaml
apiVersion: install.ate.dev/v1alpha1
kind: SubstrateInstall

namespace: ate-system
atenet:
  dataplane: agentgateway
  egress:
    credentialProvider: '{"name":"k8s.io"}'
sandboxClasses: microvm
images:
  repo: registry.airgap.local/substrate
  tag: v1.0.1
storage:
  bucketName: <gcs-bucket>
  snapshotLocation: gs://<gcs-bucket>/
```

Diese Datei als `$BASE/substrate-install.yaml` speichern, dann:

```sh
cd "$SUBSTRATE"
"$BUNDLE/bin/ate-setup" deploy ate-system \
  --config "$BASE/substrate-install.yaml"
```

Auch hier die `ATE_API_POSTGRES_*_CONNECTION_STRING` aus Variante A setzen;
ohne sie installiert der Installer das gebündelte PostgreSQL mit in den
Cluster.

Hier erwartet der Substrate-Installer für die MicroVM-Assets **GCS**:
`gcloud` muss vorhanden sein, und die Assets werden nach
`gs://<gcs-bucket>-assets` hochgeladen. Ist im Air-Gap kein GCS (oder ein
GCS-kompatibler Endpunkt) verfügbar, bleibt nur, die Assets vorab manuell in
den vom Node-Object-Store-Plugin erwarteten Bucket zu legen und eine passende
`SandboxConfig` anzuwenden. Für Nestling ist der kind-Pfad der deutlich
einfachere vollständig offline Weg, weil RustFS im Cluster liegt.

Warte, bis CRDs, Controller und `atelet` bereit sind. Prüfe:

```sh
kubectl get pods -n ate-system
kubectl get pods -n podcertificate-controller-system
kubectl get sandboxconfig microvm
kubectl get workerpool -A
```

### 7.2 Agentgateway

Zuerst die Gateway-API-CRDs aus dem Bundle anwenden:

```sh
kubectl apply -f "$BUNDLE/manifests/gateway-api.yaml"
```

Dann die Charts installieren und die Image-Referenzen auf die interne
Registry setzen:

```sh
cat > "$BASE/agentgateway-values.yaml" <<EOF
image:
  registry: $REGISTRY/agentgateway
  tag: v1.7.0
controller:
  image:
    registry: $REGISTRY/agentgateway
    repository: controller
    tag: v1.7.0
proxy:
  image:
    registry: $REGISTRY/agentgateway
    repository: agentgateway
    tag: v1.7.0
EOF

helm upgrade -i agentgateway-crds "$BUNDLE/charts/agentgateway-crds-v1.7.0.tgz" \
  -n agentgateway-system --create-namespace
helm upgrade -i agentgateway "$BUNDLE/charts/agentgateway-v1.7.0.tgz" \
  -n agentgateway-system -f "$BASE/agentgateway-values.yaml" --wait
```

Die Nestling-Objekte (Gateway, Modell und Tracing-Policy) werden in
Abschnitt 8 zusammen angewendet.

**Wichtig:** `deploy/agentgateway/20-tracing.yaml` enthält den öffentlichen
JWKS des Substrate-IdP als Inline-Snapshot. Auf einem neuen Cluster muss er
aus dem IdP übernommen werden, sonst antwortet agentgateway mit `401`:

```sh
kubectl -n ate-system port-forward svc/idp 18443:443 >/tmp/idp-pf.log 2>&1 &
sleep 2
curl -sk https://127.0.0.1:18443/openid/v1/jwks
kill %1
```

Den JSON-Inhalt in `deploy/agentgateway/20-tracing.yaml` unter `jwks.inline`
eintragen und erneut anwenden. Der `issuer` bleibt standardmäßig
`https://idp.ate-system.svc`; bei abweichendem Issuer beide Stellen anpassen.

## 8. Internen Modellendpunkt konfigurieren

Das OpenRouter-Beispiel funktioniert ohne Internet nicht. Ersetze
`deploy/agentgateway/10-openrouter.yaml` durch ein Modell für deinen internen
OpenAI-kompatiblen Endpunkt:

```sh
cd "$NESTLING/deploy/agentgateway"
mv 10-openrouter.yaml 10-internal.yaml
sed -i 's#- 10-openrouter.yaml#- 10-internal.yaml#' kustomization.yaml
```

Inhalt von `10-internal.yaml` (Beispiel):

```yaml
apiVersion: agentgateway.dev/v1alpha1
kind: AgentgatewayModel
metadata:
  name: internal-model
  namespace: agentgateway-system
spec:
  parentRefs:
    - group: gateway.networking.k8s.io
      kind: Gateway
      name: agentgateway-proxy
      sectionName: http
  match:
    model: internal/model
  provider: OpenAI
  baseURL: http://llm.airgap.local:8000/v1
```

Wenn der Endpunkt einen Key braucht:

```sh
read -rsp 'Internal model API key: ' MODEL_API_KEY; echo
kubectl -n agentgateway-system create secret generic internal-model-key \
  --from-literal=api-key="$MODEL_API_KEY" \
  --dry-run=client -o yaml | kubectl apply -f -
unset MODEL_API_KEY
```

Dann im `AgentgatewayModel` ergänzen:

```yaml
  policies:
    auth:
      secretRef:
        name: internal-model-key
        key: api-key
```

`NESTLING_MODEL_ID` in `deploy/core/42-configmap.yaml` muss exakt dem
`match.model` entsprechen (`internal/model`):

```sh
sed -i 's#^  NESTLING_MODEL_ID:.*#  NESTLING_MODEL_ID: "internal/model"#' \
  "$NESTLING/deploy/core/42-configmap.yaml"
```

`NESTLING_MODEL_BASE_URL` bleibt der agentgateway-Service. Danach neu
anwenden:

```sh
kubectl apply -k "$NESTLING/deploy/agentgateway"
```

Der Egress-Pfad bleibt unverändert: Die Sandbox erreicht nur agentgateway;
agentgateway erreicht den internen Modellendpunkt. Der Actor-JWT-Modus bleibt
`Strict`.

## 9. Nestling installieren

### 9.1 Secrets

```sh
export PATH="$BUNDLE/bin:$PATH"   # für kubectl-ate

kubectl apply -f "$NESTLING/deploy/core/00-namespace.yaml"
```

Vom Verzeichnis `$NESTLING` aus die Schritte für **Secrets und
RustFS-Zugang** sowie **Eigenes PostgreSQL** in
[DEPLOYMENT.md](../DEPLOYMENT.md#reihenfolge) ausführen. Bucket, Benutzer und
Policy legt der Job `nestling-rustfs-iam` an; die App braucht keinen
Admin-Zugang. Das
PostgreSQL muss **vor** Abschnitt 7.1 stehen: Substrate verbindet sich als
externe Datenbank damit.

### 9.2 WorkerPool und ActorTemplate

```sh
kubectl apply -f "$NESTLING/deploy/substrate/10-worker-pool.yaml"
# Optional: REA-Sandbox
kubectl apply -f "$NESTLING/deploy/substrate/11-worker-pool-rea.yaml"
kubectl ate create atespace nestling
kubectl ate create actor-template \
  -f "$NESTLING/deploy/substrate/20-runner-template.yaml"
kubectl ate create actor-template \
  -f "$NESTLING/deploy/substrate/20-runner-template.rea.yaml"
kubectl ate get actor-template -a nestling   # GOLDEN TAG abwarten
```

### 9.3 Core und Observability

```sh
kubectl apply -k "$NESTLING/deploy/core"
kubectl -n nestling rollout status deploy/nestling-app
kubectl apply -k "$NESTLING/deploy/observability"
kubectl apply --server-side --field-manager=nestling-collector-config --force-conflicts \
  -k "$NESTLING/deploy/observability/substrate/collector"
# Erst prüfen, dass der gemeinsame Prometheus die Targets scrapt:
kubectl -n otel-system delete deployment/prometheus service/prometheus --ignore-not-found
```

### 9.3a Single Sign-On (vor der ersten GUI-Nutzung)

Die `deploy/core`-Kustomization enthält das OIDC-Gate
(`48-oauth2-proxy.yaml`); ohne Keycloak-Bootstrap antworten die GUI-Routen
mit 502. Einmal nach
[DEPLOYMENT.md](../DEPLOYMENT.md#single-sign-on-mit-keycloak)
aufsetzen — die dortigen Befehle gelten unverändert, die Images
(Keycloak, oauth2-proxy) sind bereits gespiegelt und die
Image-Referenzen in Abschnitt 6.1 umgeschrieben.

### 9.4 Image-Pull-Secrets

Falls die interne Registry Auth verlangt, ergänze `imagePullSecrets` in den
Deployments für App, PostgreSQL und LGTM (RustFS liegt in `ate-system`). Für
`WorkerPool`/`atelet` müssen die Nodes bzw. containerd die Images ziehen
können.

## 10. Smoke-Test

Vorab einmal den SSO-Login aufsetzen (Secrets, Keycloak-Bootstrap und
Gate) wie in
[DEPLOYMENT.md](../DEPLOYMENT.md#single-sign-on-mit-keycloak)
beschrieben — die Images stehen bereits in der internen Registry.

```sh
# Skripte/API: der direkte App-Service umgeht das OIDC-Gate.
kubectl -n nestling port-forward svc/nestling-app 8090:8080 &
curl -fsS http://127.0.0.1:8090/readyz

# GUI: über Caddy; der Browser leitet auf den Keycloak-Login um.
kubectl -n nestling port-forward svc/caddy \
  8080:8080 8081:8081 8082:8082 8083:8083 8084:8084 &
```

Dann einen echten Job anlegen:

```sh
curl -fsS -X POST http://127.0.0.1:8090/api/jobs \
  -F 'instruction=Antworte nur mit dem Wort AIRGAP-OK.'
```

Prüfen:

1. Job wird `succeeded`.
2. `/api/jobs/<id>` liefert `final_answer`.
3. `kubectl -n agentgateway-system logs deploy/agentgateway-proxy` zeigt
   `jwt.sub=actor/nestling/nestling-job-<id>`.
4. Der Trace in Jaeger enthält `nestling.actor.sub`.
5. Ein Aufruf ohne Actor-JWT gegen agentgateway liefert `401`.

## 11. Updates und Rollback

- Neues Runner-Image: neuen Template-Namen verwenden, ConfigMap
  `NESTLING_RUNNER_IMAGE`/`NESTLING_RUNNER_TEMPLATE` aktualisieren, Golden Tag
  abwarten, App neu ausrollen.
- Der Betrieb bleibt `Strict`. Ältere Runner-Templates ohne
  `X-Nestling-Actor`-Header bekommen `401`; ein Rollback braucht ein
  kompatibles Runner-Image.
- Nach einer Rotation der Substrate-Actor-JWT-Schlüssel den Inline-JWKS in
  `20-tracing.yaml` aktualisieren.
- Images immer per Digest pinnen.

## 12. Checkliste für den Internet-PC

- [ ] `kubectl-ate` gebaut
- [ ] `ate-setup` gebaut
- [ ] `kubectl`, `helm`, `skopeo`, `openssl` für die Air-Gap-Seite mitgenommen
- [ ] bei kind: `kind`-Binary und `kindest/node`-Image mitgenommen
- [ ] App-Image gebaut
- [ ] Runner-Image gebaut
- [ ] App-/Runner-Images als Tar oder in der Registry
- [ ] Postgres 18, RustFS, OTel, Jaeger, Prometheus, AWS-CLI, LGTM gespiegelt
- [ ] Agentgateway-Controller/-Proxy gespiegelt
- [ ] Agentgateway-Charts heruntergeladen
- [ ] Gateway-API-CRDs (`gateway-api.yaml`) im Bundle
- [ ] Substrate-Quellarchiv (`substrate-src.tar.gz`) im Bundle
- [ ] `bin/microvm-assets` im Bundle
- [ ] Substrate-Images gespiegelt
- [ ] `deploy/`-Stand und `docs/AIRGAPPED.md` im Bundle
- [ ] `AgentgatewayModel` für den internen Modellendpunkt vorbereitet
- [ ] `SHA256SUMS` erstellt und geprüft

## 13. Typische Fehler

| Symptom | Ursache |
|---|---|
| `401` am Gateway | Inline-JWKS veraltet, Issuer/Audience falsch, oder Runner sendet keinen Actor-Header |
| `ImagePullBackOff` | Registry nicht erreichbar, kein Pull-Secret, Worker-Node ohne Registry-Zugriff, oder ein literales Image wurde nicht unter dem gepatchten Pfad gepusht |
| `model_not_found` | `NESTLING_MODEL_ID` passt nicht zu `AgentgatewayModel.match.model` |
| Modellaufruf schlägt fehl | agentgateway erreicht den internen Modellendpunkt nicht |
| `ate-setup` lädt von GitHub | `bin/microvm-assets` fehlt oder der Stamp passt nicht; Assets aus dem Bundle kopieren |
| `Job ... field is immutable` | Retry mit geänderten Images: `kubectl -n ate-system delete job rustfs-bucket-init` |
| `gcloud`/GCS-Fehler bei Substrate | generischer Cluster ohne GCS; kind-Pfad verwenden oder Assets vorab bereitstellen |
| `Job hängt/failed` nach Rollback | altes Runner-Template ohne Actor-Header unter `Strict` |
| Jaeger zeigt keine Traces | Collector/Jaeger nicht bereit oder Sampling/Retention |
| App startet nicht | Pflicht-Env fehlt: `NESTLING_MODEL_BASE_URL`, `NESTLING_MODEL_ID`, `NESTLING_RUNNER_TEMPLATE`, `NESTLING_RUNNER_IMAGE` |
