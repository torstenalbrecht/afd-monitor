**English** · [Deutsch](README.de.md)

# AfD Monitor

Documents the public communication of the AfD (Alternative für Deutschland), its regional and local branches and its elected officials: social media, parliaments,
municipalities, advertisements. On top of that come analyses such as coordination and narrative detection and matching against
independent fact checks.

- **Live:** <https://afd-monitor.de>
- **Methodology** (sources, thresholds, use of AI, limits; in German): <https://afd-monitor.de/methodik>
- **Licence:** [GNU AGPL-3.0](LICENSE). Anyone running the code as a service must publish their changes too.
- **Security issues:** please report confidentially as described in [SECURITY.md](SECURITY.md), not as an issue.
- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md)

Not in this repo: credentials, the list of monitored channels (it lives in the database), the keyword list of the
relevance filter (`.env`) and the collected data.

## Sources

| Source | Access |
|---|---|
| Telegram | Telethon (MTProto), public channels only |
| X/Twitter | own Nitter instance, RSS per account |
| TikTok | RSS-Bridge |
| YouTube | YouTube Data API |
| Websites, press | RSS (feedparser), relevance filter by keyword |
| Bundestag | DIP API (printed papers, questions, plenary minutes) |
| State parliaments | public parliamentary documentation |
| Municipalities | OParl interfaces of council information systems (`app/refdata/oparl_endpoints.txt`) |
| Votes, side income | abgeordnetenwatch.de API v2 (CC0) |
| Ads | Meta Ad Library API (EU reach data) |
| Fact checks | RSS of the newsrooms (CORRECTIV, tagesschau, dpa, AFP, BR24, ZDFheute, DW, Mimikama, Belltower …) |

## Architecture

```
Sources → collector workers → Redis queue → dedupe & filter → LLM summary → PostgreSQL → dashboard (FastAPI)
```

## Setup

```bash
cp .env.example .env   # enter values (Telegram API ID/hash, DB, Redis, Anthropic key, DIP key)

# Create the Telegram session once, interactively (locally, outside Docker –
# see "Getting a Telegram API ID/hash" below for how to get the credentials,
# and "Local Python environment" if scripts/telegram_login.py fails with
# ModuleNotFoundError)
mkdir -p data/telegram-session
python scripts/telegram_login.py

docker compose up -d db redis
docker compose run --rm app alembic upgrade head
docker compose up -d app
docker compose run --rm app python scripts/run_pipeline_hourly.py   # one-off test run
```

The dashboard is then at http://localhost:8000. For continuous operation see the
section "Continuous operation on a server" below.

### Local Python environment

All scripts under `scripts/` normally run INSIDE the container (`docker
compose run --rm app python scripts/...`). One exception:
`telegram_login.py` needs an interactive login (typing in an SMS/app code)
and therefore runs locally on your machine, not in the container. For that
you need a local Python environment with the project's dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt

python scripts/telegram_login.py
deactivate                       # when done
```

`.venv/` is already in `.gitignore`, so it doesn't end up in the repo. Without an activated
venv (or with missing packages) the login attempt fails with
`ModuleNotFoundError: No module named 'telethon'`; then either the
`source .venv/bin/activate` step is missing or `pip install -r requirements.txt`
hasn't been run yet.

### Getting a Telegram API ID/hash

1. Open https://my.telegram.org and sign in with the number you want to use (the code arrives in the Telegram app).
2. Choose "API development tools".
3. Create a new application (title/short name of your choice, e.g. "afd-monitor").
4. `api_id` and `api_hash` are shown immediately → enter them in `.env` as `TELEGRAM_API_ID`/`TELEGRAM_API_HASH`.
5. Then run `scripts/telegram_login.py` as above. It creates the session file the collector then uses without further confirmation.

## Migrations

```bash
alembic upgrade head        # creates posts, daily_summaries, summary_items
alembic revision -m "..."   # further migrations by hand or autogenerate
```

## Daily summary

```bash
python scripts/run_summary.py
```

Takes all relevant posts that haven't been summarised yet, groups them by
source and has Claude condense them into a factual summary bundled by topic
(`app/pipeline/summarize.py`). The system prompt explicitly
requires paraphrasing instead of quoting and a separate,
descriptive section for content that may be criminally relevant. Every processed
post is linked via `summary_items`, so nothing is included twice.

## Dashboard

```bash
uvicorn app.main:app --reload
```

- `/` – list of all daily summaries (newest first)
- `/summaries/2026-08-11` – detail view: rendered summary + list of the
  underlying sources with links to the originals
- `/healthz` – for the Podman health check / uptime monitoring

The app itself has **no login of its own**. For production, secure it in line with
the existing infrastructure: Cloudflare Tunnel as ingress + a Keycloak OIDC proxy
(e.g. oauth2-proxy) in front of it, not implemented inside the FastAPI app itself.

## Link follower

```bash
python scripts/run_link_follower.py
```

Finds links in collected posts (`app/pipeline/link_follower.py`), fetches the
target page, extracts the full text (trafilatura) and has the LLM write a
short, neutral characterisation. Deliberate limits:

- Only one hop deep, no recursive following.
- Platforms behind login walls (t.me, Facebook/Instagram/X) are
  skipped, not circumvented with anti-bot tricks.
- `extracted_text` is for internal analysis only; the dashboard
  only shows `llm_note`, never the original full text (copyright).
- Size (`MAX_CONTENT_BYTES`) and time limits per request, so a single
  broken download doesn't block the run.

## Explicitly not included: automated group joining

The Telegram collector reads every channel/group listed in
`TELEGRAM_CHANNELS`, including closed groups that the
account has joined in the regular way. There is deliberately **no** agent that
sends join requests automatically: mass auto-joining violates
Telegram's ToS, endangers the account, and covertly documenting private
group communication is, in terms of privacy and research ethics, something different from
collecting public posts. Joining a group remains a conscious, manual
decision; after that the existing collector takes over.

## Monitoring by federal state

Channels/feeds are assigned to a federal state via `app/regions.py` (`TELEGRAM_CHANNEL_BUNDESLAND`,
`RSS_FEED_BUNDESLAND`), deliberately maintained by hand,
not detected automatically. Unassigned sources count as national.

```bash
python scripts/run_summary.py --bundesland SN        # Saxony only
python scripts/run_summary.py --all-bundeslaender     # federal level + all states with new posts
```

Dashboard: `/?bundesland=SN` filters the overview accordingly.

## Party programme diff tracker

```bash
python scripts/run_program_tracker.py
```

Monitored documents are listed in `app/program_sources.py` (entered by hand;
URLs of official programmes change too rarely to make discovering them
automatically worthwhile). For every change in content a unified diff is stored
plus a short LLM assessment of what has shifted. The hash + timestamp
of each version also serve as preservation of evidence. View: `/programme`.

## Bundestag/DIP integration

The Bundestag's official, free API for parliamentary activities
(speeches, questions, motions): no legal grey areas, a structured
primary source. Request an API key informally: infoline.id3@bundestag.de (see
https://dip.bundestag.de/über-dip/hilfe/api). Enter it in `.env` as `DIP_API_KEY`;
the collector filters by date on the server side and additionally
by "AfD" in the text on the client side, to stay robust against API changes.

## Trend dashboard

`/trends` shows the frequency of matched keywords per day as a line chart
(Chart.js, loaded client-side), useful for spotting when a topic
suddenly appears in several sources at the same time.

## Investigation agent (agentic layer)

```bash
python scripts/run_agent_investigation.py
```

The difference from all other LLM calls in the project: here the
model itself decides which tools to call in which order until it calls
`finish_investigation`, rather than our code calling the model for a
single, fixed task. Available tools (`app/agent/tools.py`):

- `fetch_link` – load context from an article linked in the post
- `search_similar_posts` – check whether a topic is already documented
- `propose_candidate_source` – proposes a new source but **activates
  nothing**; it only lands in the review queue (`/candidates`)
- `finish_investigation` – completes the investigation, returns relevance + assessment

Hard limits that are deliberately not configurable:
- `MAX_STEPS = 6` per post, no unbounded loop.
- No tool for joining groups, sending messages or changing the
  collector configuration; the only way to make new sources take
  effect goes through manual approval under `/candidates` AND the
  subsequent manual entry in `app/regions.py`.
- Fetched web content (`fetch_link`) is only returned as tool result text,
  never interpreted as a new system instruction, which limits the
  damage from prompt injection attempts in third-party pages.

### Cost optimisation: Haiku triage + Batch API

Two independent levers that together cut costs significantly without loss of quality:

**Haiku pre-stage** (`app/agent/triage.py`): before a post goes through the full,
multi-step Sonnet agent, a single, cheap
Haiku request checks whether that is necessary at all. Only posts where Haiku itself
is unsure or that contain a link are escalated; all others
are done with the Haiku assessment (`agent_steps_taken = 0` marks this
in the DB). `run_agent_investigation.py` and the hourly pipeline run
triage before the full agent; escalated posts simply stay "pending"
(no new DB field needed) and are then processed further as usual.

**Message Batches API** (`app/llm_batch.py`): none of the LLM calls responds
to a live user request; everything runs in the hourly/daily
batch jobs. That's why summary, link characterisation,
programme diff assessment and Haiku triage use the Anthropic Message Batches API
instead of individual synchronous calls: half the token cost for the same
result. The only exception is the interactive Sonnet tool-use loop itself, which
needs its own intermediate result to decide the next step,
which doesn't fit the batch model. Deliberate simplification: `submit_and_wait()`
waits synchronously within the respective cron run for the result (with a
timeout, see the docstring in `app/llm_batch.py`) instead of tracking batches across several
runs; with the batch sizes typical here that is usually a matter of minutes in practice.

### Local models with Ollama

`LLM_PROVIDER=ollama` in `.env` switches the four single-response building blocks
(triage, summary, link characterisation, programme diffs) to a
local Ollama model, so these building blocks no longer cost tokens.

**What is NOT affected**: the investigation agent (`investigation_agent.py`)
still needs `ANTHROPIC_API_KEY`, regardless of `LLM_PROVIDER`; its
multi-step tool-use loop isn't ported to Ollama (see the note
above). So both providers can run in parallel: Ollama for the cheap,
frequent tasks, Sonnet only for the escalated cases in the agent.

**Setup**, two variants:

1. **Ollama in the same Docker Compose stack** (commented-out service in
   `docker-compose.yml`): `docker compose --profile ollama up -d ollama`,
   then `OLLAMA_BASE_URL=http://ollama:11434` in `.env`. For GPU acceleration
   keep the `deploy:` block in the Compose file active (needs the NVIDIA Container
   Toolkit on the host); without a GPU just leave it out. It then runs on the CPU,
   noticeably slower, but without additional requirements.
2. **Ollama directly on the host** (e.g. if it already runs for other projects):
   the `app` service in `docker-compose.yml` additionally needs
   `extra_hosts: ["host.docker.internal:host-gateway"]`, and in `.env`:
   `OLLAMA_BASE_URL=http://host.docker.internal:11434`.

Pull the models on the Ollama host first: `ollama pull llama3.1:8b` and
`ollama pull llama3.2:3b` (or other models entered in `OLLAMA_MODEL_DEFAULT` /
`OLLAMA_MODEL_TRIAGE`).

**A note on quality, to be honest**: a local 3B–8B model is probably usable for
triage classification, but noticeably weaker than Sonnet for the actual
daily summary (which should hold up journalistically), especially at cleanly paraphrasing instead of quoting
and at recognising the "irregularities" section. That's why the
provider can be switched step by step: `LLM_PROVIDER_TRIAGE=ollama` with
`LLM_PROVIDER=anthropic` sends only triage locally; summary/
link characterisation/programme diffs stay with Sonnet. A sensible
first step before entrusting the local model with the more demanding tasks.

## Continuous operation on a server (Docker + cloudflared)

Everything so far consists of manual one-off calls. For continuous operation:
`docker compose` for the three permanent services (db, redis, app), two
host-level systemd timers for the batch pipelines, and the already running
`cloudflared` service points to `localhost:8000` via an ingress rule.

**Setup:**

```bash
# On the server, e.g. under /opt/afd-monitor
git clone <your-repo> /opt/afd-monitor && cd /opt/afd-monitor
cp .env.example .env   # enter POSTGRES_PASSWORD, ANTHROPIC_API_KEY etc.
                        # leave DATABASE_URL/REDIS_URL pointing at db/redis (Compose service names)

# Create the Telegram session once locally (see Setup above), then copy it to the
# server; the folder must exist before the first docker compose up:
mkdir -p data/telegram-session
scp -r ./data/telegram-session/* server:/opt/afd-monitor/data/telegram-session/

docker compose up -d db redis
docker compose run --rm app alembic upgrade head   # once
docker compose up -d app

# Install systemd timers for the batch pipelines
sudo cp deploy/systemd/afd-monitor-*.service deploy/systemd/afd-monitor-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now afd-monitor-hourly.timer afd-monitor-daily.timer
```

The `.service` units in `deploy/systemd/` expect the repo under
`/opt/afd-monitor` (`WorkingDirectory=`); adjust the path if you use a
different one.

**cloudflared**: your existing host service only needs one additional
ingress rule, see `deploy/cloudflared/ingress-snippet.yml`. The
app itself only binds to `127.0.0.1:8000`, so without the tunnel it isn't reachable
from outside at all.

**Deploying updates** (once the one-time setup above is in place): instead of
repeating the steps by hand, `deploy.sh` + `Makefile` take care of it:

```bash
# Locally, once:
cp deploy.env.example deploy.env   # enter DEPLOY_HOST, DEPLOY_PATH

make deploy                # deploys DEPLOY_BRANCH (default: main)
make deploy REF=my-tag     # deploys a specific branch or tag
```

`deploy.sh` connects to the server via SSH and runs there: `git fetch`
+ checkout of the given ref, `docker compose build`, restart of the permanent
services, `alembic upgrade head` (idempotent, skips itself if
there is nothing new), cleanup of old images. The Makefile also bundles
all pipeline scripts for manual test runs (`make hourly`, `make daily`,
`make agent`, …) and local dev commands (`make logs`, `make shell`, `make
migrate`); `make help` shows the full list. `deploy.env` is deliberately
gitignored, since it contains server credentials.

**Important**: `deploy.sh` only covers updates, not the initial setup. It
expects the repo, `.env` and the Telegram session to already exist on the server
(see the setup block above). For a completely new server the
manual route above remains the right one.

Checking status/logs:

```bash
systemctl list-timers 'afd-monitor-*'
journalctl -u afd-monitor-hourly.service -n 50
docker compose logs -f app
```

Backups: since age+rclone is already used for other services, include the
Postgres volume (`db-data` in the Compose file) the same way, e.g. via
`pg_dump` in a cron job before the rclone sync, rather than backing up the raw volume
(more consistent while the DB is running).

## Legal (summary)

- Only publicly accessible channels/feeds, no private groups without a conscious,
  manual decision to join.
- Storing personal data (account names, post content) is subject to the
  GDPR; purpose limitation and retention periods are to be implemented in `app/pipeline/retention.py` (to follow)
  before the tool runs in production/publicly.
- No scraping behind login walls, no circumvention of terms of service.
