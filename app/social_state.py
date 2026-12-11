"""Gemeinsame Helfer fuer den taeglichen Social-Post (scripts/run_social_post.py).

Je Presseschau-Tag und Plattform wird genau einmal gepostet; was erledigt ist, steht in
app_state unter "social:posted:<tag>". Scheitert eine Plattform, versucht der naechste Lauf nur diese erneut.
"""
import json
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")
STATE_PREFIX = "social:posted:"
PLATFORMS = ("mastodon", "bluesky")


def facets(text: str) -> list:
    """Bluesky braucht Byte-Positionen, damit Links und Hashtags klickbar sind."""
    out = []
    for m in re.finditer(r"https?://[^\s]+", text):
        s, e = len(text[:m.start()].encode()), len(text[:m.end()].encode())
        out.append({"index": {"byteStart": s, "byteEnd": e},
                    "features": [{"$type": "app.bsky.richtext.facet#link", "uri": m.group(0)}]})
    for m in re.finditer(r"(?<![\w/])#(\w+)", text):
        s, e = len(text[:m.start()].encode()), len(text[:m.end()].encode())
        out.append({"index": {"byteStart": s, "byteEnd": e},
                    "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)}]})
    return out


def configured(settings) -> dict:
    return {"mastodon": bool(settings.mastodon_api_base_url and settings.mastodon_access_token),
            "bluesky": bool(settings.bluesky_handle and settings.bluesky_app_password)}


def presseschau_day() -> date:
    return datetime.now(TZ).date() - timedelta(days=1)


def load_state(db, day: date) -> dict:
    from app.models import AppState
    row = db.get(AppState, f"{STATE_PREFIX}{day.isoformat()}")
    if not row or not row.value:
        return {}
    try:
        return json.loads(row.value) if isinstance(row.value, str) else dict(row.value)
    except ValueError:
        return {}


def save_state(db, day: date, state: dict) -> None:
    from app.models import AppState
    key, now = f"{STATE_PREFIX}{day.isoformat()}", datetime.now(timezone.utc)
    val = json.dumps(state, ensure_ascii=False)
    row = db.get(AppState, key)
    if row:
        row.value, row.updated_at = val, now
    else:
        db.add(AppState(key=key, value=val, updated_at=now))
    db.commit()
