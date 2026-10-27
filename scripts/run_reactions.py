"""Reaktionskennzahlen + Stimmungsmessung manuell anstoessen."""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.pipeline.reactions import process_pending_reactions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

if __name__ == "__main__":
    db = SessionLocal()
    try:
        count = process_pending_reactions(db)
    finally:
        db.close()
    print(f"Fertig. {count} Posts verarbeitet.")
