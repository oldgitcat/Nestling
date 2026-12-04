# Substrate-Ressourcen

Diese Dateien werden nicht mit `kubectl apply` angewendet:

```sh
kubectl apply -f 10-worker-pool.yaml
kubectl apply -f 11-worker-pool-rea.yaml
kubectl ate create actor-template -f 20-runner-template.yaml
kubectl ate create actor-template -f 20-runner-template.rea.yaml
kubectl ate get actor-template -a nestling
```

- `20-runner-template.yaml` ist das Standard-Template.
- `20-runner-template.rea.yaml` ist das optionale REA-Template. Es erwartet
  das [REA-Image](../../DEPLOYMENT.md#images-bauen) und einen eigenen WorkerPool
  (`11-worker-pool-rea.yaml`), weil die REA-Werkzeuge mehr Speicher brauchen.
- Beide Templates müssen einen **GOLDEN TAG** bekommen, bevor neue Jobs sie
  verwenden.
- Die WorkerPools nutzen das Release-Image
  `ghcr.io/agent-substrate/substrate/ateworker-microvm` (Digest in
  `10-worker-pool.yaml`). Bei einem Substrate-Release-Upgrade den Digest
  mitziehen.
- `20-runner-template.previous.yaml` ist nur für einen Rückwechsel gedacht.
  Das vorherige Template sendet den `X-Nestling-Actor`-Platzhalter nicht; unter
  der `Strict`-JWT-Policy bekommt es `401`. Der Betrieb bleibt `Strict`; ein
  Rollback braucht ein Runner-Image, das den Actor-Header sendet.
- `30-egress-policy.example.yaml` ist das Beispiel (wird nie angewendet). Die App erzeugt pro Job eine eigene
  Policy mit dem Modell-Host als einzigem Ziel und Actor-JWT-Injection.
- Das Substrate-Install selbst beschreibt
  `install/substrate-install.yaml`; die Verbindung zur eigenen Datenbank
  kommt über `ATE_API_POSTGRES_*_CONNECTION_STRING` aus der Umgebung
  (Betriebsanleitung, Abschnitt Substrate-Release).
- Ein neuer Runner-Digest braucht einen **neuen Template-Namen**. Ein
  vorhandenes Template nicht mit einem anderen Image überschreiben.
- PostgreSQL ist ein eigenes Deployment in `nestling`
  (`../infra/00-postgres.yaml`); Substrate verbindet sich als externe
  Datenbank. RustFS läuft weiter in `ate-system`;
  `41-rustfs-nestling.yaml` öffnet der App den Zugang.
- Bucket, Benutzer `nestling-app` und Bucket-Policy werden einmalig mit
  dem IAM-Job eingerichtet; die Befehle stehen in
  [DEPLOYMENT.md](../../DEPLOYMENT.md#reihenfolge).
