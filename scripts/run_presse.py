"""Presse-Monitoring manuell starten."""
import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import SessionLocal
from app.collectors.presse_collector import collect_presse
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if __name__ == "__main__":
    db = SessionLocal()
    try:
        n = collect_presse(db, lookback_hours=26)
        print(f"Fertig: {n} neue Presse-Artikel")
    finally:
        db.close()
