"""Faktencheck-Pipeline: Sammeln + Matching.

Ausfuehren mit:
  docker compose run --rm app python3 scripts/run_faktencheck.py
"""
import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.pipeline.faktencheck_matcher import collect_faktenchecks, match_faktenchecks

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

if __name__ == "__main__":
    db = SessionLocal()
    try:
        n1 = collect_faktenchecks(db)
        n2 = match_faktenchecks(db)
        print(f"Fertig: {n1} Faktenchecks gesammelt, {n2} Verknüpfungen erstellt")
    finally:
        db.close()
