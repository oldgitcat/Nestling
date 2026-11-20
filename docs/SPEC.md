# Nestling — ursprüngliche MVP-Spezifikation

Dieser Text ist die ursprüngliche Anforderung aus der Planungsphase. Er wird
archiviert, damit die damaligen Randbedingungen nachvollziehbar bleiben.

Der aktuelle implementierte Stand steht in der [README](../README.md) und in
der [Betriebsanleitung](OPERATIONS.md). Einzelne Punkte – insbesondere
agentgateway, Loki, Tempo/Jaeger und die Dashboards – wurden später bewusst
über die ursprüngliche Abgrenzung hinaus ergänzt.

---

## Auftrag

Baue ausschließlich das in dieser Spezifikation beschriebene MVP.

Ein Benutzer reicht einen Auftrag und optional Dateien ein. Die Anwendung
führt goose in einer eigenen Substrate-MicroVM aus. goose verwendet einen
bereits vorhandenen OpenAI-kompatiblen Modellendpunkt. Anschließend kann
der Benutzer Status, Ergebnistext und Ergebnisdateien abrufen.

Nicht mehr implementieren als hier beschrieben. Keine vorbereitenden
Erweiterungen für spätere Funktionen bauen.

Diese Spezifikation beschreibt Anforderungen, keine bereits vorhandenen
Integrationen. Tatsächliche Schnittstellen müssen vor der Verwendung
anhand der gewählten Softwareversion geprüft werden.

Die folgenden Abschnitte sind die ursprüngliche Anforderung. Der heute
umgesetzte Stand inklusive der später ausdrücklich angeforderten
agentgateway- und Observability-Teile steht in
[README](../README.md).

## 1. Umfang

Das MVP muss genau diesen Ablauf ermöglichen:

1. Auftrag über eine einfache Weboberfläche erstellen.
2. Optional Dateien hochladen.
3. Auftrag und Eingaben dauerhaft speichern.
4. Eine eigene MicroVM über Agent Substrate starten.
5. goose darin mit dem Auftrag und den Eingaben ausführen.
6. Einen vorhandenen OpenAI-kompatiblen Endpunkt verwenden.
7. Ergebnistext und erzeugte Dateien speichern.
8. Status und Ergebnisse in der Oberfläche anzeigen.
9. Die MicroVM nach Abschluss, Fehler oder Abbruch aufräumen.

Ein Job gilt als erfolgreich, wenn der Runner erfolgreich beendet wurde
und die Ergebnisse vollständig gespeichert sind.

Eine fachliche Richtigkeit der Modellantwort wird im MVP nicht garantiert
oder automatisch bewertet.

## 2. Festgelegter Stack

| Aufgabe | Komponente |
|---|---|
| Backend | Python mit FastAPI |
| Oberfläche | einfache serverseitig gerenderte HTML-Seiten |
| Dauerhafter Workflow | DBOS Transact |
| Metadaten und Workflow-Persistenz | PostgreSQL |
| Dateiablage | RustFS über eine S3-kompatible Schnittstelle |
| Isolierte Ausführung | Agent Substrate |
| Agent innerhalb der MicroVM | goose |
| Modellzugriff | vorhandener OpenAI-kompatibler Endpunkt |
| Deployment | Kubernetes |

Agent Substrate:

https://github.com/agent-substrate/substrate

Substrate direkt verwenden. Agent Executor / AX nicht verwenden.

Bestehende Dienste und vorhandene Repository-Strukturen bevorzugen.
Keine parallelen Implementierungen derselben Aufgabe anlegen.

## 3. Nicht Bestandteil des MVP

Folgendes nicht implementieren:

- Reviewer oder zweites Modell,
- Multi-Agent-Zusammenarbeit,
- Goosetown oder gtwall,
- Docling,
- OCR oder automatische PDF-/Office-Konvertierung,
- Modellserver oder vLLM-Deployment,
- Modell-Downloads oder Modellverwaltung,
- agentgateway-Integration,
- OpenBao-Integration,
- Keycloak oder oauth2-proxy,
- Benutzerkonten und Mandantenverwaltung,
- MLflow,
- Git- oder Skill-PR-Workflows,
- Zot- oder cosign-Integration,
- eigenes Monitoring-Dashboard,
- Suspend/Resume,
- automatische Korrekturschleifen,
- automatische Wiederholung fehlgeschlagener Agentenläufe,
- Autoscaling,
- umfangreiches Frontend-Framework,
- generische Plugin- oder Multi-Runtime-Architektur.

Diese Funktionen auch nicht als leere Module oder Platzhalter vorbereiten.

> Hinweis: Das ist die ursprüngliche Abgrenzung. agentgateway und der
> Observability-Stack (Prometheus, Tempo, Grafana, Dashboards,
> Goose-Tracing) wurden später ausdrücklich angefordert und sind
> umgesetzt. Details unter [README](../README.md).

## 4. Betriebsgrenze

Das MVP ist ein internes Einzelbenutzersystem ohne Anmeldung.

Es darf nicht öffentlich erreichbar sein. Der Zugriff erfolgt über einen
lokalen Port-Forward oder einen bereits abgesicherten internen Zugang.

Diese Einschränkung in der Betriebsanleitung deutlich dokumentieren.

Der reguläre Jobbetrieb soll ohne öffentliches Internet funktionieren.
Dazu müssen Runner-Image und Modellendpunkt intern verfügbar sein.

Das initiale Beschaffen und Bauen von Software ist davon getrennt.

## 5. Architektur

    Browser
       |
    FastAPI mit einfacher HTML-Oberfläche
       |
       +---- PostgreSQL
       |
       +---- RustFS
       |
    DBOS-Worker
       |
    kleiner Substrate-Adapter
       |
    eigene MicroVM pro Job
       |
    Job-Runner + goose
       |
    vorhandener OpenAI-kompatibler Endpunkt

API und Worker dürfen denselben Codebestand verwenden. Separate
Microservices sind nicht erforderlich.

### Verantwortlichkeiten

FastAPI:

- Eingaben validieren,
- Jobs anlegen,
- Dateien annehmen,
- Status anzeigen,
- Ergebnisse bereitstellen,
- Abbruch anfordern.

DBOS-Worker:

- Jobablauf ausführen,
- Runtime starten und beobachten,
- Ergebnisse übernehmen,
- Fehler und Abbruch behandeln,
- Aufräumen auslösen.

Substrate:

- die isolierte Ausführungsumgebung bereitstellen.

Job-Runner:

- Arbeitsbereich vorbereiten,
- goose starten,
- dessen Prozess überwachen,
- Ergebnistext und Ergebnisdateien einsammeln,
- einen eindeutigen Abschlussstatus liefern.

## 6. Vorab zu prüfende Voraussetzungen

Vor der Implementierung des vollständigen Ablaufs prüfen:

1. Welche Substrate-Version verwendet wird.
2. Wie diese Version im Zielcluster betrieben wird.
3. Welches unterstützte Backend tatsächlich MicroVMs startet.
4. Ob die Cluster-Nodes die nötige Virtualisierung unterstützen.
5. Wie Start, Statusabfrage, Beendigung und Aufräumen funktionieren.
6. Wie Eingaben und Ergebnisse übertragen werden können.
7. Wie goose nichtinteraktiv gestartet wird.
8. Wie goose für den vorhandenen Modellendpunkt konfiguriert wird.
9. Welche Modell-API-Funktionen goose dafür tatsächlich benötigt.

Keine APIs, CLI-Optionen oder fertigen Integrationen erfinden.

Wenn eine Kernanforderung nicht erfüllbar ist, den konkreten Blocker melden.
MicroVMs nicht stillschweigend durch normale Container oder Pods ersetzen.

## 7. Job erstellen

Ein Auftrag enthält:

- einen nicht leeren Auftragstext,
- optional eine oder mehrere Dateien.

Für das MVP gelten:

- maximal 10 Eingabedateien pro Job,
- maximal 20 MiB pro Datei,
- maximal 50 MiB Eingaben insgesamt,
- standardmäßig 15 Minuten Laufzeitlimit pro Job,
- höchstens ein gleichzeitig ausgeführter Job.

Grenzwerte zentral konfigurierbar machen.

Weitere Jobs warten in der Queue.

Dateien als unvertrauenswürdige Daten behandeln:

- sichere interne Dateinamen verwenden,
- ursprünglichen Namen nur als Metadatum speichern,
- Pfadausbrüche verhindern,
- keine automatische Archivextraktion,
- Dateitypen nicht automatisch ausführen.

Keine automatische Konvertierung versprechen.
Für den ersten Integrationstest einfache Textdateien verwenden.

## 8. Arbeitsbereich und Runner

Jede Ausführung erhält einen eigenen Arbeitsbereich:

    /workspace/input/
    /workspace/output/
    /workspace/tmp/

Eingaben liegen unter `/workspace/input/`.

goose erhält:

- den Auftragstext,
- die Pfade der Eingabedateien,
- die Anweisung, abzuliefernde Dateien unter `/workspace/output/` abzulegen.

Die Pfade sind unsere interne Runner-Konvention, keine behauptete
Substrate-Schnittstelle.

Der Runner muss:

1. Eingaben bereitstellen.
2. goose nichtinteraktiv starten.
3. Laufzeitlimit und Abbruch beachten.
4. Prozessfehler erkennen.
5. Die finale Antwort als UTF-8-Text erfassen.
6. Reguläre Ergebnisdateien aus dem Output-Verzeichnis einsammeln.
7. Einen maschinenlesbaren Abschlussstatus liefern.

Symlinks und Pfade außerhalb des Output-Verzeichnisses dürfen nicht als
Ergebnisdateien übernommen werden.

Für Ergebnisdateien ebenfalls Größen- und Mengenlimits vorsehen.

Agentenfehler dürfen nicht durch einen erfolgreichen Runner-Exitcode
verdeckt werden.

## 9. Modellendpunkt

Es wird genau ein vorhandener OpenAI-kompatibler Endpunkt verwendet.

Erforderliche Konfiguration:

- Base-URL,
- Modell-ID,
- optionaler API-Key,
- Request-Timeout.

Keinen Modellserver installieren.

Keine öffentlichen Anbieter als Fallback verwenden.

> Umsetzung: Der Endpunkt ist der interne agentgateway-Proxy
> (`http://agentgateway-proxy.agentgateway-system.svc.cluster.local/v1`),
> der OpenRouter mit einem festen Modell anspricht. Die Sandbox selbst
> erhält keinen direkten Internetzugang; siehe
> [README](../README.md).

Prüfe mit der gewählten goose-Version:

- die tatsächlich verwendete API,
- Tool-Calling, falls benötigt,
- Streaming, falls verwendet,
- notwendige Parameter,
- verständliche Behandlung von Fehlerantworten.

„OpenAI-kompatibel“ nicht ungeprüft mit vollständiger API-Kompatibilität
gleichsetzen.

API-Keys über Kubernetes Secrets bzw. zur Laufzeit injizierte
Konfiguration bereitstellen. Nicht in Images, Git, Auftragstexten oder
Logs speichern.

## 10. Dateiübertragung

RustFS speichert Eingaben und Ergebnisse.

Wähle nach Prüfung der Substrate-Schnittstellen genau einen einfachen
Übertragungsweg zwischen Anwendung und MicroVM.

Bevorzugt:

- Die Anwendung verwaltet RustFS-Zugriffe.
- Der Runner erhält nur Zugriff auf die Dateien seines Jobs.
- Keine allgemeinen RustFS-Zugangsdaten in der MicroVM.

Falls zeitlich begrenzte signierte URLs verwendet werden:

- nur für konkrete Jobobjekte ausstellen,
- ausreichende Gültigkeitsdauer vorsehen,
- Ablauf und Übertragungsfehler behandeln,
- URLs nicht protokollieren.

Große Dateiinhalte nicht in PostgreSQL oder Workflow-Payloads speichern.

Ergebnisdateien erst veröffentlichen, wenn ihre Übertragung vollständig
abgeschlossen ist.

## 11. Persistenz

Ein kleines Datenmodell reicht aus.

### Job

Mindestens speichern:

- ID,
- Auftragstext,
- Status,
- Erstellungszeit,
- Startzeit,
- Endzeit,
- Laufzeitlimit,
- Runtime-Ausführungsreferenz,
- Modell-ID,
- verwendete Runner-Image-Referenz,
- finale Antwort,
- bereinigte Fehlermeldung,
- Abbruchanforderung.

### Artifact

Mindestens speichern:

- ID,
- Job-ID,
- Typ: Eingabe oder Ergebnis,
- RustFS-Objektschlüssel,
- ursprünglicher Dateiname,
- Größe,
- Medientyp.

PostgreSQL speichert Metadaten.
RustFS speichert Dateien.

Keine zusätzlichen fachlichen Datenmodelle ohne konkreten MVP-Bedarf.

## 12. Jobzustände

Verwende diese Zustände:

- `queued`
- `starting`
- `running`
- `publishing`
- `succeeded`
- `failed`
- `cancelled`

Bedeutung:

- `queued`: wartet auf Ausführung.
- `starting`: Ausführungsumgebung wird angelegt.
- `running`: Runner arbeitet.
- `publishing`: Ergebnisse werden übernommen.
- `succeeded`: Ausführung und Ergebnisspeicherung erfolgreich.
- `failed`: technischer Fehler oder Laufzeitüberschreitung.
- `cancelled`: durch Benutzer abgebrochen.

Fehlerursachen getrennt vom Status speichern.

Ein Cleanup-Fehler muss sichtbar bleiben und erneut bearbeitet werden,
auch wenn das Agentenergebnis bereits erfolgreich gespeichert wurde.

## 13. Zuverlässigkeit

### Keine automatischen neuen Agentenversuche

Ein fehlgeschlagener Agentenlauf wird nicht automatisch neu gestartet.

Der Benutzer kann über einen neuen Job einen weiteren Versuch auslösen.

Begrenzte Wiederholungen für reine Statusabfragen und sichere
Dateiübertragungen sind erlaubt.

### Doppelstarts vermeiden

Workflow-Wiederaufnahme darf nicht blind eine zweite MicroVM starten.

Vorhandene Runtime-Ausführungsreferenzen wiederverwenden und abgleichen.

Den Fall berücksichtigen, dass die Runtime einen Start angenommen hat,
die Anwendung aber vor dem Speichern der Referenz abstürzt.

Dafür vorhandene Korrelations- oder Idempotenzmöglichkeiten prüfen.
Falls die Runtime dafür keine ausreichende Schnittstelle bietet, die
verbleibende Einschränkung ausdrücklich dokumentieren.

### Worker-Neustart

Nach einem Neustart:

- nicht abgeschlossene Jobs laden,
- vorhandene Ausführungen identifizieren,
- deren Status abgleichen,
- Beobachtung oder Ergebnisübernahme fortsetzen,
- nicht rekonstruierbare Ausführungen nachvollziehbar als Fehler behandeln.

Keine automatische Wiederholung von Agentenarbeit behaupten.

### Abbruch und Timeout

Bei einem wartenden Job verhindert Abbruch den Start.

Bei einem aktiven Job muss Abbruch die tatsächliche Ausführung beenden.

Bei Timeout:

- Ausführung stoppen,
- Fehlerursache speichern,
- Job auf `failed` setzen,
- Ressourcen aufräumen.

### Aufräumen

Beendete oder abgebrochene MicroVMs entfernen.

Ein einfacher periodischer Abgleich muss liegen gebliebene Ressourcen
erkennen und Cleanup erneut versuchen.

Keine Runtime-Ressource löschen, deren Zuordnung zur Anwendung nicht
eindeutig ist.

## 14. Minimale Netzwerk- und Secret-Regeln

Auch ohne agentgateway ist kein unkontrollierter Internetzugang gewünscht.

Nutze die tatsächlich unterstützten Substrate-Netzwerkmechanismen für
explizite Freigaben.

Erlaube nur die für das MVP notwendigen Verbindungen:

- Modellendpunkt,
- gewählter Dateiübertragungsweg,
- technisch notwendige Runtime-Kommunikation.

Die konkrete Durchsetzung praktisch testen und dokumentieren.

Keine PostgreSQL-Zugangsdaten, Kubernetes-Zugangsdaten oder allgemeinen
Storage-Zugangsdaten an goose geben.

Keine Secrets in Logs oder herunterladbare Diagnoseausgaben schreiben.

## 15. Weboberfläche und API

Die Oberfläche benötigt nur:

### Jobliste

- Job-ID,
- kurzer Auftragsauszug,
- Status,
- Erstellungszeit.

### Job erstellen

- Textfeld für Auftrag,
- optionaler Datei-Upload,
- Absenden.

### Jobdetails

- Auftrag,
- Status,
- Zeitangaben,
- Eingabedateien,
- finale Antwort,
- Ergebnisdateien mit Download,
- verständliche Fehlermeldung,
- Abbrechen-Schaltfläche für nicht abgeschlossene Jobs.

Einfaches periodisches Aktualisieren reicht.
Keine WebSockets erforderlich.

Mindestens diese API-Funktionen anbieten:

- Job erstellen,
- Jobs auflisten,
- Jobdetails abrufen,
- Abbruch anfordern,
- Artefakt herunterladen.

Die konkrete Route-Gestaltung konsistent und schlicht halten.

Modellgenerierte Texte und hochgeladene Inhalte nicht ungeprüft als HTML
rendern. Downloads standardmäßig als Dateianhang ausliefern.

## 16. Konfiguration

Alle umgebungsabhängigen Werte zentral konfigurieren:

- PostgreSQL-Verbindung,
- RustFS-Endpunkt und Bucket,
- RustFS-Zugangsdaten,
- Substrate-Verbindung und benötigte Authentifizierung,
- Runner-Image,
- Modell-Base-URL,
- Modell-ID,
- optionaler Modell-API-Key,
- Laufzeitlimit,
- Datei- und Ergebnislimits,
- notwendige Netzwerkfreigaben.

Eine Beispielkonfiguration ohne echte Zugangsdaten mitliefern.

Keine Substrate-Konfigurationsfelder erfinden: erst nach Prüfung der
gewählten Version festlegen.

Das MVP führt nur einen Job gleichzeitig aus.
Dafür keine verteilte Scheduler-Plattform bauen.

## 17. Deployment

Liefere:

- Container-Build für die Anwendung,
- Container-Build für den Runner,
- einfache Kubernetes-Manifeste oder eine vorhandene passende
  Deployment-Struktur,
- Beispielkonfiguration,
- verständliche Start- und Testanleitung.

Keine zusätzliche Helm-Abstraktion bauen, wenn das Repository dafür
noch keinen Bedarf oder Standard hat.

Dokumentiere:

- erforderliche externe Dienste,
- getestete Versionen,
- notwendige Cluster- und Virtualisierungsvoraussetzungen,
- Einrichtung des Modellendpunkts in der Konfiguration,
- sichere Erreichbarkeit der Oberfläche,
- Start eines Beispieljobs,
- Abbruch und Fehlerdiagnose,
- bekannte Einschränkungen.

## 18. Tests und Abnahme

### Automatisierte Tests

Mindestens testen:

- Auftragsvalidierung,
- Upload-Limits und sichere Dateipfade,
- Jobzustände,
- Fehler bei Runtime-Start,
- Modell-/Runner-Fehler,
- Abbruch,
- Timeout,
- fehlgeschlagene Ergebnisübertragung,
- Cleanup,
- Wiederanlauf ohne blinden Doppelstart.

Für diese Tests darf ein klar gekennzeichneter Fake-Adapter verwendet
werden.

### Echter Integrationstest

Zusätzlich mindestens einen vollständigen Durchlauf mit:

- echtem Substrate,
- echter MicroVM,
- echtem goose,
- dem vorgesehenen Modellendpunkt,
- PostgreSQL,
- RustFS.

Testauftrag:

> Lies die bereitgestellte Textdatei, fasse sie kurz zusammen und
> speichere die Zusammenfassung zusätzlich als summary.txt im
> Output-Verzeichnis.

Abnahme erfüllt, wenn:

1. Der Job über die Oberfläche erstellt werden kann.
2. Die Eingabedatei im Runner ankommt.
3. Eine eigene MicroVM verwendet wird.
4. goose den konfigurierten Modellendpunkt aufruft.
5. Finale Antwort und summary.txt abrufbar sind.
6. Status und Dateien nach Anwendungsneustart erhalten bleiben.
7. Abbruch und Timeout die Ausführung tatsächlich stoppen.
8. Ein Worker-Neustart definiert behandelt wird.
9. Nicht erlaubte Netzwerkziele blockiert sind.
10. Keine MicroVM dauerhaft zurückbleibt.
11. Keine Secrets in Logs oder Ergebnissen auftauchen.

Nicht ausgeführte Tests ausdrücklich als nicht ausgeführt kennzeichnen.

## 19. Arbeitsreihenfolge

In dieser Reihenfolge arbeiten:

1. Repository und vorhandene Infrastruktur prüfen.
2. Reale Substrate- und goose-Schnittstellen prüfen.
3. Einen minimalen MicroVM-Runner starten und wieder entfernen.
4. Einen Modellaufruf über goose erfolgreich ausführen.
5. Eingabe- und Ergebnisübertragung implementieren.
6. Persistenten Workflow und Fehlerbehandlung ergänzen.
7. Einfache Oberfläche ergänzen.
8. Abbruch, Timeout und Wiederanlauf testen.
9. Deployment- und Betriebsanleitung fertigstellen.

Bei einem grundlegenden technischen Blocker stoppen und ihn konkret
beschreiben, statt die Architektur stillschweigend zu ändern.

## 20. Fertig bedeutet

Das MVP ist fertig, wenn der definierte End-to-End-Ablauf funktioniert,
die Abnahmekriterien geprüft sind und der Betrieb dokumentiert ist.

Danach stoppen.

Keine Reviewer, weiteren Agenten, Integrationen oder zusätzlichen
Plattformfunktionen implementieren.
