"""Taeglich Pipeline: Programm-Tracker -> Zusammenfassungen"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Post
from app.pipeline.program_tracker import check_all_sources
from app.pipeline.summarize import generate_daily_summaries

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def run_stage(name, fn):
    logger.info("=== %s ===", name)
    try:
        fn()
    except Exception:
        logger.exception("Fehler in '%s', fahre fort.", name)


def main():
    def tracker():
        db = SessionLocal()
        try:
            check_all_sources(db)
        finally:
            db.close()

    def summaries():
        db = SessionLocal()
        try:
            laender = [r[0] for r in db.execute(select(Post.bundesland).distinct().where(Post.bundesland.is_not(None)))]
            generate_daily_summaries(db, bundeslaender=[None, *laender])
        finally:
            db.close()

    run_stage("program_tracker", tracker)
    run_stage("summaries", summaries)
    logger.info("Taeglich Pipeline abgeschlossen.")


if __name__ == "__main__":
    main()
