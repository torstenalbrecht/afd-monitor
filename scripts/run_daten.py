"""Datenquellen manuell abrufen."""
import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import SessionLocal
from app.collectors.daten_collector import run_all
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if __name__ == "__main__":
    db = SessionLocal()
    try:
        results = run_all(db)
        for k, v in results.items():
            print(f"  {k}: {v}")
    finally:
        db.close()
