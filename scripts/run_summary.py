"""Tageszusammenfassung manuell anstoessen"""
import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Post
from app.pipeline.summarize import generate_daily_summaries

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundesland", default=None)
    parser.add_argument("--all-bundeslaender", action="store_true")
    args = parser.parse_args()
    db = SessionLocal()
    try:
        scopes = [args.bundesland]
        if args.all_bundeslaender:
            scopes = [None, *(r[0] for r in db.execute(select(Post.bundesland).distinct().where(Post.bundesland.is_not(None))))]
        for s in generate_daily_summaries(db, bundeslaender=scopes):
            print(f"\n--- {s.bundesland or 'Bund'} ---\n{s.summary_text}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
