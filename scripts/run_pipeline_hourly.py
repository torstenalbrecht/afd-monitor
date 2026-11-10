"""Stuendliche Pipeline: Collect -> Links -> Triage -> Agent"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent.investigation_agent import investigate_pending
from app.agent.triage import triage_pending
from app.collectors.dip_collector import DIPCollector
from app.collectors.rss_collector import RSSCollector
from app.collectors.telegram_collector import TelegramCollector
from app.collectors.tiktok_collector import TikTokCollector
from app.db import SessionLocal
from app.pipeline.dedupe import persist_items
from app.pipeline.link_follower import process_pending_links
from app.pipeline.reactions import process_pending_reactions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

COLLECTORS = [TelegramCollector(), RSSCollector(), DIPCollector(), TikTokCollector()]


def run_stage(name, fn):
    logger.info("=== %s ===", name)
    try:
        fn()
    except Exception:
        logger.exception("Fehler in '%s', fahre fort.", name)


def main():
    def collect():
        # Jeder Sammler fuer sich: faellt einer aus (z. B. Telegram-Sitzung), laufen die anderen weiter.
        total, failed = 0, []
        for c in COLLECTORS:
            name = type(c).__name__
            db = SessionLocal()
            try:
                n = persist_items(db, c.collect())
                total += n
                logger.info("Collect %s: %d neue Posts", name, n)
            except Exception:
                db.rollback()
                failed.append(name)
                logger.exception("Collect %s fehlgeschlagen, fahre mit den anderen fort.", name)
            finally:
                db.close()
        logger.info("Collect: %d neue Posts%s", total, f" (fehlgeschlagen: {', '.join(failed)})" if failed else "")

    def link_follower():
        db = SessionLocal()
        try:
            process_pending_links(db)
        finally:
            db.close()

    def reactions():
        db = SessionLocal()
        try:
            process_pending_reactions(db)
        finally:
            db.close()

    def agent():
        db = SessionLocal()
        try:
            triage_pending(db)
            investigate_pending(db, escalated_only=True)     # Warteschlange der Eskalationen, neueste zuerst
        finally:
            db.close()

    run_stage("collect", collect)
    run_stage("link_follower", link_follower)
    run_stage("reactions", reactions)
    run_stage("agent", agent)
    logger.info("Stuendliche Pipeline abgeschlossen.")


if __name__ == "__main__":
    main()
