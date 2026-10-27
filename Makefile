.PHONY: test secrets public help build up down restart logs ps migrate shell \
        telegram-login hourly daily agent links programs summary deploy

COMPOSE := docker compose

help:
	@echo "Lokale Entwicklung:"
	@echo "  make build          Image bauen"
	@echo "  make up             Starten (db, redis, app)"
	@echo "  make down           Stoppen"
	@echo "  make restart        Neu starten"
	@echo "  make logs           App-Logs verfolgen"
	@echo "  make ps             Container-Status"
	@echo "  make migrate        Alembic-Migrationen"
	@echo "  make shell          Shell im Container"
	@echo "  make telegram-login Einmaliger Telegram-Login"
	@echo ""
	@echo "Pipelines:"
	@echo "  make hourly         Collectors + Link-Follower + Agent"
	@echo "  make daily          Programm-Tracker + Zusammenfassungen"
	@echo "  make agent          Triage + Untersuchungs-Agent"
	@echo "  make links          Nur Link-Follower"
	@echo "  make programs       Nur Programm-Tracker"
	@echo "  make summary        Nur Tageszusammenfassung"
	@echo "  make social         Social-Media-Post (Screenshot + Mastodon/Bluesky)"
	@echo ""
	@echo "  make deploy [REF=branch-oder-tag]"

build:
	$(COMPOSE) build

up:
	$(COMPOSE) up -d db redis app

down:
	$(COMPOSE) down

restart: down up

logs:
	$(COMPOSE) logs -f app

ps:
	$(COMPOSE) ps

migrate:
	$(COMPOSE) run --rm app alembic upgrade head

shell:
	$(COMPOSE) exec app bash

telegram-login:
	$(COMPOSE) run --rm app python scripts/telegram_login.py

hourly:
	$(COMPOSE) run --rm app python scripts/run_pipeline_hourly.py

daily:
	$(COMPOSE) run --rm app python scripts/run_pipeline_daily.py

agent:
	$(COMPOSE) run --rm app python scripts/run_agent_investigation.py

links:
	$(COMPOSE) run --rm app python scripts/run_link_follower.py

reactions:
	$(COMPOSE) run --rm app python scripts/run_reactions.py

programs:
	$(COMPOSE) run --rm app python scripts/run_program_tracker.py

summary:
	$(COMPOSE) run --rm app python scripts/run_summary.py

social:
	$(COMPOSE) run --rm app python scripts/run_social_post.py

deploy:
	./deploy.sh $(REF)


# ── Qualitaet & Veroeffentlichung ──────────────────────────────────────────
test:
	ADMIN_ALLOW_OPEN=1 python -m pytest -q tests

secrets:
	gitleaks git --redact --no-banner .

# Oeffentliche Fassung aktualisieren: make public PUBLIC=../afd-monitor-public [MSG="..."]
public:
	bash scripts/export_public.sh $(PUBLIC) $(if $(MSG),--commit "$(MSG)")
