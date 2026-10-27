"""Archiv-Pipeline: Screenshots + Löschungserkennung.

Ausfuehren mit:
  docker compose run --rm app python3 scripts/run_archiver.py
"""
import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.pipeline.archiver import archive_new_posts, check_deleted_posts

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

if __name__ == "__main__":
    db = SessionLocal()
    try:
        logger.info("=== Archivierung startet ===")
        n1 = archive_new_posts(db, limit=50)
        logger.info("=== Löschungsprüfung ===")
        n2 = check_deleted_posts(db, limit=100)
        logger.info("Fertig: %d archiviert, %d als gelöscht erkannt", n1, n2)
    finally:
        db.close()
