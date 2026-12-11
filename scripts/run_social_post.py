"""Täglicher Social-Media-Post auf Mastodon und Bluesky: Presseschau als Text, dazu das Statistik-Bild
(Beiträge pro Tag nach Quelle, app/social_card.py) mit Alternativtext.

Gepostet wird je Presseschau-Tag und Plattform genau einmal (app/social_state.py). Der Job darf deshalb
öfter laufen (deploy/jobs.conf): Scheitert eine Plattform, holt ein späterer Lauf nur diese nach.
KI-Kennzeichnung gemäß EU AI Act Art. 50 in jedem Post. Scheitert das Bild, geht der Post ohne Bild raus.

    python3 scripts/run_social_post.py            # normaler Lauf
    python3 scripts/run_social_post.py --status   # nur anzeigen, was erledigt ist
"""
import logging, sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select
from app.db import SessionLocal
from app.models import DailySummary
from app.config import get_settings
from app import social_state as social

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

MASTODON_MAX = 480
BLUESKY_MAX  = 295
HASHTAGS     = "#AfD #Antifa #Zivilgesellschaft #no_afd #afdverbot"
KI_LABEL     = "🤖 KI-Text (EU AI Act Art. 50)"
SITE         = "https://afd-monitor.de"
CARD_PATH    = "/tmp/afd-monitor-statistik.png"


def shorten(text: str, limit: int) -> str:
    """Auf `limit` Zeichen kuerzen: moeglichst am Satzende, sonst am Wortende mit …"""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit * 0.5:
        return cut[:end + 1]
    return cut[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:–-") + "…"


def build_text(summary: DailySummary, max_len: int) -> str:
    t = summary.summary_date
    header = f"Presseschau {t.strftime('%d.%m.%Y')}\n\n"
    footer = f"\n\n{KI_LABEL}\n{HASHTAGS}\n{SITE}/summaries/{t.isoformat()}"
    return header + shorten(summary.summary_text, max_len - len(header) - len(footer)) + footer


def make_card(db):
    """Statistik-Bild und Alternativtext; (None, "") wenn etwas fehlt -- der Post geht dann ohne Bild."""
    try:
        from app import social_card
        from app.stats_public import public_stats
        c = social_card.card_data(public_stats(db, days=31))
        if not c["bars"]:
            return None, ""
        Path(CARD_PATH).write_bytes(social_card.render(c))
        return CARD_PATH, social_card.alt_text(c)
    except Exception as e:
        logger.warning("Statistik-Bild fehlgeschlagen (Post ohne Bild): %s", e)
        return None, ""


def post_mastodon(text: str, image_path, alt: str, settings) -> bool:
    try:
        from mastodon import Mastodon
        m = Mastodon(api_base_url=settings.mastodon_api_base_url,
                     access_token=settings.mastodon_access_token)
        media_id = None
        if image_path and Path(image_path).exists():
            media    = m.media_post(image_path, mime_type="image/png",
                                    description=alt[:1500] or "Statistik des AfD-Monitors")
            media_id = media["id"]
        m.status_post(text[:MASTODON_MAX], media_ids=[media_id] if media_id else None)
        logger.info("Mastodon: gepostet (%d Z)", len(text))
        return True
    except Exception:
        logger.exception("Mastodon-Fehler")
        return False


def post_bluesky(text: str, image_path, alt: str, settings) -> bool:
    try:
        import httpx
        resp = httpx.post(
            "https://bsky.social/xrpc/com.atproto.server.createSession",
            json={"identifier": settings.bluesky_handle,
                  "password":   settings.bluesky_app_password},
        )
        resp.raise_for_status()
        session = resp.json()
        token, did = session["accessJwt"], session["did"]
        text = text[:BLUESKY_MAX]
        record: dict = {
            "$type": "app.bsky.feed.post",
            "text":  text,
            "facets": social.facets(text),          # Link und Hashtags klickbar
            "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "langs": ["de"],
        }
        if image_path and Path(image_path).exists():
            with open(image_path, "rb") as f:
                img = f.read()
            blob = httpx.post(
                "https://bsky.social/xrpc/com.atproto.repo.uploadBlob",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "image/png"},
                content=img,
            )
            if blob.status_code == 200:
                record["embed"] = {"$type": "app.bsky.embed.images",
                                   "images": [{"image": blob.json()["blob"],
                                               "alt": alt[:2000] or "Statistik des AfD-Monitors",
                                               "aspectRatio": {"width": 1200, "height": 675}}]}
        httpx.post(
            "https://bsky.social/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {token}"},
            json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
        ).raise_for_status()
        logger.info("Bluesky: gepostet (%d Z)", len(text))
        return True
    except Exception:
        logger.exception("Bluesky-Fehler")
        return False


def main() -> None:
    settings = get_settings()
    day = social.presseschau_day()
    db = SessionLocal()
    try:
        state = social.load_state(db, day)
        on = [p for p, ok in social.configured(settings).items() if ok]
        open_ = [p for p in on if p not in state]
        logger.info("Presseschau %s: erledigt %s, offen %s", day, ", ".join(state) or "nichts", ", ".join(open_) or "nichts")
        if "--status" in sys.argv or not open_:
            if not on:
                logger.warning("Weder Mastodon noch Bluesky eingerichtet — Zugangsdaten in der .env prüfen")
            return
        summary = db.scalars(
            select(DailySummary)
            .where(DailySummary.summary_date == day)
            .where(DailySummary.bundesland.is_(None))
        ).first()
        if not summary:
            logger.warning("Keine Bund-Zusammenfassung für %s", day)
            return
        image, alt = make_card(db)
        for p, fn, maxlen in (("mastodon", post_mastodon, MASTODON_MAX), ("bluesky", post_bluesky, BLUESKY_MAX)):
            if p not in open_:
                continue
            text = build_text(summary, maxlen)
            logger.info("%s (%d Z): %s", p, len(text), text[:80])
            if fn(text, image, alt, settings):
                state[p] = {"art": "text", "zeit": datetime.now(timezone.utc).isoformat()}
                social.save_state(db, day, state)
    finally:
        db.close()


if __name__ == "__main__":
    main()
