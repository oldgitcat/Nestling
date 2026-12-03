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
- `30-egress-policy.yaml` ist die Vorlage. Die App erzeugt pro Job eine eigene
  Policy mit dem Modell-Host als einzigem Ziel und Actor-JWT-Injection.
- Ein neuer Runner-Digest braucht einen **neuen Template-Namen**. Ein
  vorhandenes Template nicht mit einem anderen Image überschreiben.
- PostgreSQL und RustFS laufen in `ate-system`. `40-postgres-nestling.yaml`
  und `41-rustfs-nestling.yaml` öffnen der App den Zugang; die Datenbankrolle
  legt `postgres-nestling.sql` an.
- `bootstrap/` legt den Nestling-Bucket, den Benutzer `nestling-app` und
  dessen Bucket-Policy als Job an. Vorher `nestling-secrets` und
  `rustfs-admin` anlegen; Details in [DEPLOYMENT.md](../../DEPLOYMENT.md#reihenfolge).
