[English](README.md) · **Deutsch**

# AfD-Monitor

Dokumentiert die öffentliche Kommunikation der AfD, ihrer Gliederungen und Mandatsträger: Social Media, Parlamente,
Kommunen, Werbeanzeigen. Dazu kommen Auswertungen wie Koordinations- und Narrativ-Erkennung und der Abgleich mit
unabhängigen Faktenchecks.

- **Live:** <https://afd-monitor.de>
- **Methodik** (Quellen, Schwellenwerte, KI-Einsatz, Grenzen): <https://afd-monitor.de/methodik>
- **Lizenz:** [GNU AGPL-3.0](LICENSE). Wer den Code als Dienst betreibt, muss seine Änderungen ebenfalls veröffentlichen.
- **Sicherheitslücken:** bitte vertraulich nach [SECURITY.md](SECURITY.md), nicht als Issue.
- **Mitmachen:** [CONTRIBUTING.md](CONTRIBUTING.md)

Nicht in diesem Repo: Zugangsdaten, die Liste der beobachteten Kanäle (liegt in der Datenbank), die Stichwortliste des
Relevanzfilters (`.env`) und die gesammelten Daten.

## Quellen

| Quelle | Zugang |
|---|---|
| Telegram | Telethon (MTProto), nur öffentliche Kanäle |
| X/Twitter | eigene Nitter-Instanz, RSS je Konto |
| TikTok | RSS-Bridge |
| YouTube | YouTube Data API |
| Websites, Presse | RSS (feedparser), Relevanzfilter per Stichwort |
| Bundestag | DIP-API (Drucksachen, Anfragen, Plenarprotokolle) |
| Landtage | öffentliche Parlamentsdokumentationen |
| Kommunen | OParl-Schnittstellen der Ratsinformationssysteme (`app/refdata/oparl_endpoints.txt`) |
| Abstimmungen, Nebeneinkünfte | abgeordnetenwatch.de API v2 (CC0) |
| Werbeanzeigen | Meta Ad Library API (EU-Reichweitendaten) |
| Faktenchecks | RSS der Redaktionen (CORRECTIV, tagesschau, dpa, AFP, BR24, ZDFheute, DW, Mimikama, Belltower …) |

## Architektur

```
Quellen → Collector-Worker → Redis-Queue → Dedupe & Filter → LLM-Zusammenfassung → PostgreSQL → Dashboard (FastAPI)
```

## Setup

```bash
cp .env.example .env   # Werte eintragen (Telegram API-ID/Hash, DB, Redis, Anthropic-Key, DIP-Key)

# Telegram-Session einmalig interaktiv erzeugen (lokal, außerhalb Docker —
# siehe "Telegram API-ID/Hash bekommen" unten für den Weg zu den Zugangsdaten,
# und "Lokale Python-Umgebung" falls scripts/telegram_login.py mit
# ModuleNotFoundError abbricht)
mkdir -p data/telegram-session
python scripts/telegram_login.py

docker compose up -d db redis
docker compose run --rm app alembic upgrade head
docker compose up -d app
docker compose run --rm app python scripts/run_pipeline_hourly.py   # einmaliger Testlauf
```

Dashboard danach unter http://localhost:8000. Für den Dauerbetrieb siehe
Abschnitt "Dauerbetrieb auf einem Server" weiter unten.

### Lokale Python-Umgebung

Alle Scripts unter `scripts/` laufen normalerweise IM Container (`docker
compose run --rm app python scripts/...`). Eine Ausnahme:
`telegram_login.py` braucht einen interaktiven Login (SMS-/App-Code eintippen)
und läuft deshalb lokal auf deinem Rechner, nicht im Container — dafür
brauchst du eine lokale Python-Umgebung mit den Projekt-Abhängigkeiten:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt

python scripts/telegram_login.py
deactivate                       # wenn fertig
```

`.venv/` ist bereits in `.gitignore` — landet nicht im Repo. Ohne aktivierte
venv (oder mit fehlenden Paketen) bricht der Login-Versuch mit
`ModuleNotFoundError: No module named 'telethon'` ab — dann fehlt entweder der
`source .venv/bin/activate`-Schritt oder `pip install -r requirements.txt`
wurde noch nicht ausgeführt.

### Telegram API-ID/Hash bekommen

1. https://my.telegram.org öffnen, mit der gewünschten Nummer einloggen (Code kommt per Telegram-App).
2. "API development tools" auswählen.
3. Neue Anwendung anlegen (Titel/Kurzname frei wählbar, z.B. "afd-monitor").
4. `api_id` und `api_hash` werden sofort angezeigt → in `.env` als `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` eintragen.
5. Danach `scripts/telegram_login.py` wie oben ausführen — erzeugt die Session-Datei, die der Collector danach ohne erneute Bestätigung nutzt.

## Migrationen

```bash
alembic upgrade head        # legt posts, daily_summaries, summary_items an
alembic revision -m "..."   # weitere Migrationen von Hand oder autogenerate
```

## Tägliche Zusammenfassung

```bash
python scripts/run_summary.py
```

Nimmt alle relevanten, noch nicht zusammengefassten Posts, gruppiert sie nach
Quelle und lässt sie von Claude zu einer thematisch gebündelten, sachlichen
Zusammenfassung verdichten (`app/pipeline/summarize.py`). Der System-Prompt
verpflichtet explizit auf Paraphrase statt Zitat und auf einen separaten,
deskriptiven Abschnitt für strafrechtlich auffällige Inhalte. Jeder verarbeitete
Post wird über `summary_items` verknüpft, damit nichts doppelt einfließt.

## Dashboard

```bash
uvicorn app.main:app --reload
```

- `/` — Liste aller Tageszusammenfassungen (neueste zuerst)
- `/summaries/2026-08-11` — Detailansicht: gerenderte Zusammenfassung + Liste der
  zugrunde liegenden Quellen mit Link zum Original
- `/healthz` — für Podman-Healthcheck / Uptime-Monitoring

Die App selbst hat **kein eigenes Login**. Für den produktiven Betrieb analog zur
bestehenden Infra absichern: Cloudflare Tunnel als Ingress + Keycloak-OIDC-Proxy
(z.B. oauth2-proxy) davor, nicht in der FastAPI-App selbst implementieren.

## Link-Follower

```bash
python scripts/run_link_follower.py
```

Findet Links in gesammelten Posts (`app/pipeline/link_follower.py`), ruft die
Zielseite ab, extrahiert den Volltext (trafilatura) und lässt das LLM eine
kurze, neutrale Charakterisierung schreiben. Bewusste Grenzen:

- Nur ein Hop tief, keine rekursive Weiterverfolgung.
- Plattformen hinter Login-Wällen (t.me, Facebook/Instagram/X) werden
  übersprungen, nicht mit Anti-Bot-Tricks umgangen.
- `extracted_text` ist nur für die interne Analyse gedacht — im Dashboard wird
  nur `llm_note` angezeigt, nie der Original-Volltext (Urheberrecht).
- Größen- (`MAX_CONTENT_BYTES`) und Zeitlimits pro Request, damit ein einzelner
  defekter Download den Lauf nicht blockiert.

## Ausdrücklich nicht enthalten: automatisiertes Gruppen-Beitreten

Der Telegram-Collector liest jeden Kanal/jede Gruppe aus, die unter
`TELEGRAM_CHANNELS` eingetragen ist — inklusive geschlossener Gruppen, denen der
Account regulär beigetreten ist. Es gibt bewusst **keinen** Agenten, der
automatisiert Beitrittsanfragen stellt: Massen-Auto-Join verstößt gegen
Telegrams ToS, gefährdet den Account, und das verdeckte Dokumentieren privater
Gruppenkommunikation ist datenschutz- und forschungsethisch etwas anderes als
das Sammeln öffentlicher Posts. Gruppenbeitritt bleibt eine bewusste, manuelle
Entscheidung — danach übernimmt der bestehende Collector.

## Landesgruppen-Monitoring

Kanäle/Feeds werden über `app/regions.py` (`TELEGRAM_CHANNEL_BUNDESLAND`,
`RSS_FEED_BUNDESLAND`) einem Bundesland zugeordnet — bewusst von Hand gepflegt,
nicht automatisch erkannt. Nicht zugeordnete Quellen gelten als bundesweit.

```bash
python scripts/run_summary.py --bundesland SN        # nur Sachsen
python scripts/run_summary.py --all-bundeslaender     # Bund + alle Länder mit neuen Posts
```

Dashboard: `/?bundesland=SN` filtert die Übersicht entsprechend.

## Wahlprogramm-Diff-Tracker

```bash
python scripts/run_program_tracker.py
```

Beobachtete Dokumente stehen in `app/program_sources.py` (von Hand einzutragen —
URLs offizieller Programme ändern sich zu selten, um das automatisch zu
entdecken). Bei jeder inhaltlichen Änderung wird ein Unified-Diff gespeichert
plus eine kurze LLM-Einordnung, was sich verschoben hat. Hash + Zeitstempel
jeder Version dienen zugleich als Beweissicherung. Ansicht: `/programme`.

## Bundestag/DIP-Anbindung

Offizielle, kostenlose API des Bundestags für parlamentarische Aktivitäten
(Reden, Anfragen, Anträge) — keine rechtlichen Grauzonen, strukturierte
Primärquelle. API-Key formlos anfordern: infoline.id3@bundestag.de (siehe
https://dip.bundestag.de/über-dip/hilfe/api). In `.env` als `DIP_API_KEY`
eintragen; der Collector filtert serverseitig nach Datum und clientseitig
zusätzlich nach "AfD" im Text, um robust gegen API-Änderungen zu bleiben.

## Trend-Dashboard

`/trends` zeigt die Häufigkeit gematchter Keywords pro Tag als Liniendiagramm
(Chart.js, clientseitig geladen) — nützlich, um zu sehen, wenn ein Thema
plötzlich in mehreren Quellen gleichzeitig auftaucht.

## Untersuchungs-Agent (agentische Schicht)

```bash
python scripts/run_agent_investigation.py
```

Der Unterschied zu allen anderen LLM-Aufrufen im Projekt: hier entscheidet das
Modell selbst, welche Tools es in welcher Reihenfolge aufruft, bis es
`finish_investigation` aufruft — nicht unser Code ruft das Modell für eine
einzelne, feste Aufgabe auf. Verfügbare Tools (`app/agent/tools.py`):

- `fetch_link` — Kontext aus einem im Post verlinkten Artikel nachladen
- `search_similar_posts` — prüfen, ob ein Thema schon dokumentiert ist
- `propose_candidate_source` — schlägt eine neue Quelle vor, **aktiviert aber
  nichts** — landet nur in der Review-Warteschlange (`/candidates`)
- `finish_investigation` — schließt ab, liefert Relevanz + Einordnung

Harte Grenzen, die bewusst nicht konfigurierbar sind:
- `MAX_STEPS = 6` pro Post — kein unbegrenzter Loop.
- Kein Tool zum Beitreten von Gruppen, Senden von Nachrichten oder Ändern der
  Collector-Konfiguration — die einzige Möglichkeit, neue Quellen zu wirken zu
  bringen, führt über die manuelle Freigabe unter `/candidates` UND den
  anschließenden manuellen Eintrag in `app/regions.py`.
- Abgerufener Web-Inhalt (`fetch_link`) wird nur als Tool-Ergebnis-Text
  zurückgegeben, nie als neue Systemanweisung interpretiert — begrenzt den
  Schaden durch Prompt-Injection-Versuche in fremden Seiten.

### Kostenoptimierung: Haiku-Triage + Batch API

Zwei unabhängige Hebel, zusammen deutliche Kostensenkung ohne Qualitätsverlust:

**Haiku-Vorstufe** (`app/agent/triage.py`): Bevor ein Post den vollen,
mehrschrittigen Sonnet-Agenten durchläuft, prüft eine einzelne, günstige
Haiku-Anfrage, ob das überhaupt nötig ist. Nur Posts, bei denen Haiku selbst
unsicher ist oder die einen Link enthalten, werden eskaliert — alle anderen
sind mit der Haiku-Einschätzung fertig (`agent_steps_taken = 0` markiert das
in der DB). `run_agent_investigation.py` und die stündliche Pipeline rufen
Triage vor dem vollen Agenten auf; escalierte Posts bleiben einfach "pending"
(kein neues DB-Feld nötig) und werden danach ganz normal weiterverarbeitet.

**Message Batches API** (`app/llm_batch.py`): Keiner der LLM-Aufrufe reagiert
auf eine Live-Nutzeranfrage — alles läuft in den stündlichen/täglichen
Batch-Jobs. Deshalb nutzen Zusammenfassung, Link-Charakterisierung,
Programm-Diff-Einordnung und Haiku-Triage die Anthropic Message Batches API
statt einzelner synchroner Aufrufe — halbe Token-Kosten bei identischem
Ergebnis. Ausgenommen ist nur der interaktive Sonnet-Tool-Use-Loop selbst, der
sein eigenes Zwischenergebnis braucht, um den nächsten Schritt zu entscheiden
— das passt nicht zum Batch-Modell. Bewusste Vereinfachung: `submit_and_wait()`
wartet synchron innerhalb des jeweiligen Cron-Laufs auf das Ergebnis (mit
Timeout, siehe Docstring in `app/llm_batch.py`) statt Batches über mehrere
Läufe hinweg zu verfolgen — bei den hier üblichen Batch-Größen in der Praxis
meist eine Sache von Minuten.

### Lokale Modelle mit Ollama

`LLM_PROVIDER=ollama` in `.env` schaltet die vier Ein-Antwort-Bausteine
(Triage, Zusammenfassung, Link-Charakterisierung, Programm-Diffs) auf ein
lokales Ollama-Modell um — keine Token-Kosten mehr für diese Bausteine.

**Was NICHT betroffen ist**: der Untersuchungs-Agent (`investigation_agent.py`)
braucht weiterhin `ANTHROPIC_API_KEY`, unabhängig von `LLM_PROVIDER` — sein
mehrschrittiger Tool-Use-Loop ist nicht auf Ollama portiert (siehe Hinweis
oben). Beide Provider können also parallel laufen: Ollama für die günstigen,
häufigen Aufgaben, Sonnet nur für die eskalierten Fälle im Agenten.

**Setup**, zwei Varianten:

1. **Ollama im selben Docker-Compose-Stack** (auskommentierter Service in
   `docker-compose.yml`): `docker compose --profile ollama up -d ollama`,
   dann `OLLAMA_BASE_URL=http://ollama:11434` in `.env`. Für GPU-Beschleunigung
   den `deploy:`-Block im Compose-File aktiv lassen (braucht NVIDIA Container
   Toolkit auf dem Host); ohne GPU einfach weglassen — läuft dann auf CPU,
   spürbar langsamer, aber ohne zusätzliche Voraussetzungen.
2. **Ollama direkt auf dem Host** (z.B. wenn er schon für andere Projekte
   läuft): `app`-Service in `docker-compose.yml` braucht zusätzlich
   `extra_hosts: ["host.docker.internal:host-gateway"]`, und in `.env`:
   `OLLAMA_BASE_URL=http://host.docker.internal:11434`.

Modelle vorher auf dem Ollama-Host ziehen: `ollama pull llama3.1:8b` und
`ollama pull llama3.2:3b` (oder andere, in `OLLAMA_MODEL_DEFAULT` /
`OLLAMA_MODEL_TRIAGE` eingetragene Modelle).

**Qualitäts-Hinweis, ehrlich gesagt**: Ein lokales 3B-8B-Modell ist bei der
Triage-Klassifikation vermutlich brauchbar, bei der eigentlichen
Tageszusammenfassung (die journalistisch Bestand haben soll) aber spürbar
schwächer als Sonnet — insbesondere beim sauberen Paraphrasieren statt Zitieren
und beim Erkennen des "Auffälligkeiten"-Abschnitts. Deshalb lässt sich der
Provider stufenweise umstellen: `LLM_PROVIDER_TRIAGE=ollama` bei
`LLM_PROVIDER=anthropic` schickt nur die Triage lokal, Zusammenfassung/
Link-Charakterisierung/Programm-Diffs bleiben bei Sonnet — ein sinnvoller
erster Schritt, bevor man dem lokalen Modell auch die inhaltlich
anspruchsvolleren Aufgaben anvertraut.

## Dauerbetrieb auf einem Server (Docker + cloudflared)

Alles bisher Genannte sind manuelle Einzel-Aufrufe. Für den Dauerbetrieb:
`docker compose` für die drei Dauerdienste (db, redis, app), zwei
host-level-systemd-Timer für die Batch-Pipelines, und der bereits laufende
`cloudflared`-Service zeigt per Ingress-Regel auf `localhost:8000`.

**Setup:**

```bash
# Auf dem Server, z.B. unter /opt/afd-monitor
git clone <dein-repo> /opt/afd-monitor && cd /opt/afd-monitor
cp .env.example .env   # POSTGRES_PASSWORD, ANTHROPIC_API_KEY etc. eintragen
                        # DATABASE_URL/REDIS_URL auf db/redis (Compose-Service-Namen) lassen

# Telegram-Session einmalig lokal erzeugen (siehe Setup oben), dann auf den
# Server übertragen — der Ordner muss vor dem ersten docker compose up existieren:
mkdir -p data/telegram-session
scp -r ./data/telegram-session/* server:/opt/afd-monitor/data/telegram-session/

docker compose up -d db redis
docker compose run --rm app alembic upgrade head   # einmalig
docker compose up -d app

# systemd-Timer für die Batch-Pipelines installieren
sudo cp deploy/systemd/afd-monitor-*.service deploy/systemd/afd-monitor-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now afd-monitor-hourly.timer afd-monitor-daily.timer
```

Die `.service`-Units in `deploy/systemd/` erwarten das Repo unter
`/opt/afd-monitor` (`WorkingDirectory=`) — Pfad anpassen, falls du einen
anderen nutzt.

**cloudflared**: dein bestehender Host-Service muss nur eine zusätzliche
Ingress-Regel bekommen, siehe `deploy/cloudflared/ingress-snippet.yml` — die
App selbst bindet nur an `127.0.0.1:8000`, ist also ohne den Tunnel gar nicht
von außen erreichbar.

**Updates deployen** (nachdem das einmalige Setup oben steht): statt die
Schritte händisch zu wiederholen, übernimmt das `deploy.sh` + `Makefile`:

```bash
# Lokal, einmalig:
cp deploy.env.example deploy.env   # DEPLOY_HOST, DEPLOY_PATH eintragen

make deploy                # deployt DEPLOY_BRANCH (Standard: main)
make deploy REF=mein-tag   # deployt einen bestimmten Branch oder Tag
```

`deploy.sh` verbindet sich per SSH zum Server und führt dort aus: `git fetch`
+ Checkout des angegebenen Refs, `docker compose build`, Dauerdienste neu
starten, `alembic upgrade head` (idempotent, überspringt sich selbst wenn
nichts Neues ansteht), alte Images aufräumen. Das Makefile bündelt außerdem
alle Pipeline-Scripts für manuelle Testläufe (`make hourly`, `make daily`,
`make agent`, …) und lokale Dev-Commands (`make logs`, `make shell`, `make
migrate`) — `make help` zeigt die volle Liste. `deploy.env` ist bewusst
gitignored, da dort Server-Zugangsdaten stehen.

**Wichtig**: `deploy.sh` deckt nur Updates ab, nicht das Erst-Setup — es
erwartet, dass das Repo, `.env` und die Telegram-Session auf dem Server schon
existieren (siehe Setup-Block oben). Für einen komplett neuen Server bleibt
der manuelle Weg oben der richtige.

Status/Logs prüfen:

```bash
systemctl list-timers 'afd-monitor-*'
journalctl -u afd-monitor-hourly.service -n 50
docker compose logs -f app
```

Backups: da du bereits age+rclone für andere Dienste nutzt, würde ich das
Postgres-Volume (`db-data` im Compose-File) genauso einbinden — z.B. per
`pg_dump` in einen Cron-Job vor dem rclone-Sync, statt das rohe Volume zu
sichern (konsistenter bei laufender DB).

## Rechtliches (Kurzfassung)

- Nur öffentlich zugängliche Kanäle/Feeds, keine privaten Gruppen ohne bewusste,
  manuelle Beitrittsentscheidung.
- Speicherung personenbezogener Daten (Account-Namen, Post-Inhalte) unterliegt der
  DSGVO — Zweckbindung und Löschfristen sind in `app/pipeline/retention.py` (folgt)
  zu implementieren, bevor das Tool produktiv/öffentlich läuft.
- Kein Scraping hinter Login-Wällen, keine ToS-Umgehung.
