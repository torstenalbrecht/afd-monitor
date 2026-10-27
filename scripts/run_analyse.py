"""Parlamentarische Anfragen-Analyse + Cross-Partei-Vergleich.

Ausfuehren mit:
  docker compose run --rm app python3 scripts/run_analyse.py
"""
import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.pipeline.anfragen_analyse import analyse_anfragen
from app.pipeline.cross_partei import analyse_cross_partei

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

if __name__ == "__main__":
    db = SessionLocal()
    try:
        print("=== Anfragen-Analyse (90 Tage) ===")
        r1 = analyse_anfragen(db, tage=90)
        print(f"Gesamt: {r1.get('gesamt_anfragen', 0)} Anfragen")
        print("Top-Themen:")
        for thema, count in r1.get("top_themen", [])[:5]:
            print(f"  {count:3d}x  {thema}")

        print("\n=== Cross-Partei-Vergleich (30 Tage) ===")
        r2 = analyse_cross_partei(db, lookback_days=30)
        print(f"Gesamt: {r2.get('gesamt_drucksachen', 0)} Drucksachen")
        print("Anfragen pro Fraktion:")
        for f, c in r2.get("fraktion_count", {}).items():
            print(f"  {c:3d}x  {f}")
        if r2.get("afd_exklusiv_themen"):
            print(f"AfD-exklusive Themen: {', '.join(r2['afd_exklusiv_themen'][:5])}")
    finally:
        db.close()
