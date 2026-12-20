"""Social-Media-Posts auf Mastodon und Bluesky: Text aus der Presseschau, dazu das Statistik-Bild
(Beitraege pro Tag nach Quelle, app/social_card.py) mit Alternativtext.

Gepostet wird nur von Hand: ueber /admin/redaktion/social (app/redaktion.py) oder
`python3 scripts/run_social_post.py --datum JJJJ-MM-TT --jetzt`. Grundlage ist immer eine
veroeffentlichte Presseschau. Was gepostet ist, steht je Tag und Plattform in app_state (app/social_state.py).
"""
import logging
from datetime import datetime, timezone
from pathlib import Path

from app import social_state as social

logger = logging.getLogger(__name__)

MASTODON_MAX = 500
BLUESKY_MAX  = 300
HASHTAGS     = "#AfD #Antifa #Zivilgesellschaft #no_afd #afdverbot"
SITE         = "https://afd-monitor.de"
CARD_PATH    = "/tmp/afd-monitor-statistik.png"


def shorten(text: str, limit: int) -> str:
    """Auf `limit` Zeichen kuerzen: moeglichst am Satzende, sonst am Wortende mit …"""
    text = " ".join((text or "").replace("#", "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit * 0.5:
        return cut[:end + 1]
    return cut[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:–-") + "…"


def build_text(summary, max_len: int) -> str:
    """Vorschlag fuer den Post; wird vor dem Posten im Admin-Bereich bearbeitet."""
    t = summary.summary_date
    header = f"Presseschau {t.strftime('%d.%m.%Y')}\n\n"
    footer = f"\n\n{HASHTAGS}\n{SITE}/summaries/{t.isoformat()}"
    return header + shorten(_plain(summary.summary_text), max_len - len(header) - len(footer)) + footer


def _plain(md: str) -> str:
    """Markdown grob zu Text: Ueberschriften, Fettdruck und Aufzaehlungszeichen weg."""
    import re
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", md or "", flags=re.M)
    t = re.sub(r"^\s*[-*+]\s+", "", t, flags=re.M)
    return t.replace("**", "").replace("__", "")


def make_card(db, path: str = CARD_PATH):
    """Statistik-Bild und Alternativtext; (None, "") wenn etwas fehlt -- der Post geht dann ohne Bild."""
    try:
        from app import social_card
        from app.stats_public import public_stats
        c = social_card.card_data(public_stats(db, days=31))
        if not c["bars"]:
            return None, ""
        Path(path).write_bytes(social_card.render(c))
        return path, social_card.alt_text(c)
    except Exception as e:
        logger.warning("Statistik-Bild fehlgeschlagen (Post ohne Bild): %s", e)
        return None, ""


def post_mastodon(text: str, image_path, alt: str, settings):
    """(ok, Meldung)"""
    if len(text) > MASTODON_MAX:
        return False, f"Text zu lang ({len(text)} von {MASTODON_MAX} Zeichen)"
    try:
        from mastodon import Mastodon
        m = Mastodon(api_base_url=settings.mastodon_api_base_url, access_token=settings.mastodon_access_token)
        media_id = None
        if image_path and Path(image_path).exists():
            media = m.media_post(image_path, mime_type="image/png",
                                 description=(alt or "Statistik des AfD-Monitors")[:1500])
            media_id = media["id"]
        st = m.status_post(text, media_ids=[media_id] if media_id else None)
        logger.info("Mastodon: gepostet (%d Z)", len(text))
        return True, (st.get("url") if isinstance(st, dict) else "") or "gepostet"
    except Exception as e:
        logger.exception("Mastodon-Fehler")
        return False, f"{type(e).__name__}: {e}"[:300]


def post_bluesky(text: str, image_path, alt: str, settings):
    """(ok, Meldung)"""
    if len(text) > BLUESKY_MAX:
        return False, f"Text zu lang ({len(text)} von {BLUESKY_MAX} Zeichen)"
    try:
        import httpx
        resp = httpx.post("https://bsky.social/xrpc/com.atproto.server.createSession",
                          json={"identifier": settings.bluesky_handle, "password": settings.bluesky_app_password},
                          timeout=30)
        resp.raise_for_status()
        session = resp.json()
        token, did = session["accessJwt"], session["did"]
        record: dict = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "facets": social.facets(text),          # Link und Hashtags klickbar
            "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "langs": ["de"],
        }
        if image_path and Path(image_path).exists():
            blob = httpx.post("https://bsky.social/xrpc/com.atproto.repo.uploadBlob",
                              headers={"Authorization": f"Bearer {token}", "Content-Type": "image/png"},
                              content=Path(image_path).read_bytes(), timeout=60)
            if blob.status_code == 200:
                record["embed"] = {"$type": "app.bsky.embed.images",
                                   "images": [{"image": blob.json()["blob"],
                                               "alt": (alt or "Statistik des AfD-Monitors")[:2000],
                                               "aspectRatio": {"width": 1200, "height": 675}}]}
        httpx.post("https://bsky.social/xrpc/com.atproto.repo.createRecord",
                   headers={"Authorization": f"Bearer {token}"},
                   json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
                   timeout=30).raise_for_status()
        logger.info("Bluesky: gepostet (%d Z)", len(text))
        return True, "gepostet"
    except Exception as e:
        logger.exception("Bluesky-Fehler")
        return False, f"{type(e).__name__}: {e}"[:300]


POSTERS = {"mastodon": post_mastodon, "bluesky": post_bluesky}
LIMITS = {"mastodon": MASTODON_MAX, "bluesky": BLUESKY_MAX}


def post(db, day, texts: dict, image_path, alt: str, settings) -> dict:
    """Postet die uebergebenen Texte ({plattform: text}) und merkt sich Erfolge je Tag. -> {plattform: (ok, meldung)}"""
    state = social.load_state(db, day)
    out = {}
    for p, text in texts.items():
        if p not in POSTERS:
            continue
        ok, msg = POSTERS[p](text.strip(), image_path, alt, settings)
        out[p] = (ok, msg)
        if ok:
            state[p] = {"art": "text+bild" if image_path else "text", "zeit": datetime.now(timezone.utc).isoformat(),
                        "von": "redaktion"}
            social.save_state(db, day, state)
    return out
