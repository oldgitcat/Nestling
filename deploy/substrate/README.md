# Substrate-Ressourcen

Diese Dateien werden nicht mit `kubectl apply` angewendet:

```sh
kubectl apply -f 10-worker-pool.yaml
kubectl ate create actor-template -f 20-runner-template.yaml
kubectl ate get actor-template -a nestling
```

- `20-runner-template.yaml` ist das aktuelle Template. Es muss einen
  **GOLDEN TAG** bekommen, bevor neue Jobs es verwenden.
- `20-runner-template.previous.yaml` ist nur für einen Rückwechsel gedacht.
  Das vorherige Template sendet den `X-Nestling-Actor`-Platzhalter nicht; unter
  der `Strict`-JWT-Policy bekommt es `401`. Für einen Rollback zusätzlich die
  JWT-Policy in `deploy/agentgateway/20-tracing.yaml` auf `Optional` setzen
  oder entfernen.
- `30-egress-policy.yaml` ist die Vorlage. Die App erzeugt pro Job eine eigene
  Policy mit dem Modell-Host als einzigem Ziel.
- Ein neuer Runner-Digest braucht einen **neuen Template-Namen**. Ein
  vorhandenes Template nicht mit einem anderen Image überschreiben.
