"""CLI: python -m app.discovery.run [--source wikidata|websites|mentions|forwards|all] [--dry-run] [--min-mentions N]

Funde landen nur in der Freigabe-Liste (/admin/candidates), nie direkt als beobachteter Kanal."""
import argparse
import logging

from app.db import SessionLocal
from app.discovery import sources
from app.discovery.store import propose

logger = logging.getLogger("discovery")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", choices=["wikidata", "websites", "mentions", "forwards", "all"], default="all")
    ap.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts speichern")
    ap.add_argument("--min-mentions", type=int, default=3)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    want = lambda s: args.source in (s, "all")  # noqa: E731
    db = SessionLocal()
    try:
        found, sites = [], list(sources.load_seeds())
        if want("wikidata"):
            try:
                f, s = sources.from_wikidata()
                logger.info("Wikidata: %d Kanaele, %d Webseiten", len(f), len(s))
                found += f
                sites += s
            except Exception as e:
                logger.error("Wikidata fehlgeschlagen: %s", e)
        if want("websites") and sites:
            f = sources.from_websites(sites)
            logger.info("Webseiten: %d Kanaele aus %d Seiten", len(f), len(sites))
            found += f
        if want("mentions"):
            f = sources.from_mentions(db, min_mentions=args.min_mentions)
            logger.info("Erwaehnungen: %d haeufig verlinkte Kanaele", len(f))
            found += f

        if want("forwards"):
            f = sources.from_forwards(db)
            logger.info("Weiterleitungen: %d Telegram-Kanaele, aus denen mehrere beobachtete Kanaele weiterleiten", len(f))
            found += f

        stats = propose(db, found, dry_run=args.dry_run)
        print(("[dry-run] " if args.dry_run else "") + "Ergebnis:")
        for k, v in sorted(stats.items()):
            print(f"  {k}: {v}")
        if not stats:
            print("  nichts gefunden")
    finally:
        db.close()


if __name__ == "__main__":
    main()
