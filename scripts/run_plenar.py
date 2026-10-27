"""Plenarprotokolle und Drucksachen der AfD manuell sammeln."""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.collectors.plenar_collector import collect_plenar_reden, collect_drucksachen

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

if __name__ == "__main__":
    db = SessionLocal()
    try:
        reden = collect_plenar_reden(db, lookback_days=7)
        druck = collect_drucksachen(db, lookback_days=14)
        print(f"Fertig: {reden} Reden, {druck} Drucksachen")
    finally:
        db.close()
