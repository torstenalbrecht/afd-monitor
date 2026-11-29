"""Presseschau-Video automatisch auf Mastodon und Bluesky posten (Instagram und X bleiben Handarbeit).

Ablauf je Lauf (Job social_post, alle 15 Minuten von 7 bis 22 Uhr, scripts/run_social_post.py):
  1. Fuer den Presseschau-Tag (gestern) schon gepostet?        -> nichts tun
  2. Video freigegeben und fertig gerendert (/admin/video)?     -> Video posten
  3. Noch kein Video, aber Ausweich-Uhrzeit erreicht?           -> wie bisher Text mit Screenshot posten
  4. sonst                                                      -> warten, naechster Lauf

Jede Plattform wird einzeln vermerkt (app_state "social:posted:<tag>"). Scheitert eine, versucht der naechste Lauf
nur diese erneut; doppelt gepostet wird nicht.

Einstellungen in der .env (alle optional):
    SOCIAL_VIDEO=true                  false = wie frueher nur Text um 7:30
    SOCIAL_TEXT_FALLBACK_HOUR=21       ab dieser Stunde (Berlin) Text statt Video, wenn keins fertig ist; -1 = nie
"""
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

TZ = ZoneInfo("Europe/Berlin")
STATE_PREFIX = "social:posted:"
PLATFORMS = ("mastodon", "bluesky")
MASTODON_MAX = 480
BLUESKY_MAX = 300                      # Grapheme; Umlaute und Emoji zaehlen hier wie ein Zeichen
KI_LABEL = "🤖 KI-Sprecherfigur, Text KI-gestützt erstellt und von Hand geprüft (EU AI Act Art. 50)"
HASHTAGS = "#AfD #Presseschau #Zivilgesellschaft"
SITE = "https://afd-monitor.de"
VIDEO_W, VIDEO_H = 1080, 1920
BSKY = "https://bsky.social"
BSKY_VIDEO = "https://video.bsky.app"


# ── Einstellungen ───────────────────────────────────────────────────────────

def video_enabled() -> bool:
    return os.getenv("SOCIAL_VIDEO", "true").strip().lower() not in ("0", "false", "nein", "no", "off")


def fallback_hour() -> int:
    try:
        return int(os.getenv("SOCIAL_TEXT_FALLBACK_HOUR", "21"))
    except ValueError:
        return 21


# ── reine Funktionen (getestet) ─────────────────────────────────────────────

def decide(state: dict, video_ready: bool, now_hour: int, fb_hour: int, video_on: bool = True,
           platforms=PLATFORMS) -> str:
    """'done' | 'video' | 'text' | 'wait'. state = {plattform: {...}} bereits erledigter Posts,
    platforms = die eingerichteten Plattformen."""
    if not platforms or all(p in state for p in platforms):
        return "done"
    if any(state.get(p, {}).get("art") == "text" for p in PLATFORMS):
        return "text"                       # angefangen mit Text: dabei bleiben, nicht nachtraeglich Video
    if not video_on:
        return "text"
    if video_ready:
        return "video"
    if fb_hour >= 0 and now_hour >= fb_hour:
        return "text"
    return "wait"


def datum(day: date) -> str:
    monate = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
              "November", "Dezember"]
    return f"{day.day}. {monate[day.month - 1]} {day.year}"


def video_text(day: date, title: str, max_len: int) -> str:
    """Kurzer Begleittext zum Video. Der Inhalt steckt im Video; hier nur Titel, KI-Hinweis, Link."""
    head = f"AfD-Monitor: Presseschau vom {datum(day)}"
    tail = f"\n\n{KI_LABEL}\n{HASHTAGS}\n{SITE}"
    title = re.sub(r"\s+", " ", title or "").strip()
    room = max_len - len(head) - len(tail) - 2
    if title and room > 20:
        if len(title) > room:
            title = title[:room - 1].rstrip() + "…"
        return f"{head}\n\n{title}{tail}"
    return head + tail


def alt_text(day: date, script_text: str, max_len: int) -> str:
    """Bildbeschreibung: wer spricht und was gesagt wird (Untertitel sind im Bild, nicht als Text vorhanden)."""
    lead = f"Gezeichnete KI-Sprecherfigur liest die AfD-Monitor-Presseschau vom {datum(day)} vor. Gesprochener Text: "
    body = re.sub(r"\s+", " ", script_text or "").strip()
    if len(lead) + len(body) > max_len:
        body = body[:max_len - len(lead) - 1].rstrip() + "…"
    return lead + body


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


def pds_endpoint(session: dict) -> str:
    """PDS des Kontos aus dem DID-Dokument der Sitzung (bsky.social leitet sonst nur weiter)."""
    for svc in (session.get("didDoc") or {}).get("service", []):
        if svc.get("id", "").endswith("#atproto_pds") and svc.get("serviceEndpoint"):
            return svc["serviceEndpoint"].rstrip("/")
    return BSKY


# ── Zustand ─────────────────────────────────────────────────────────────────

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


def ready_video(db, day: date):
    """(Entwurf, Pfad) wenn das Video fuer den Tag freigegeben und fertig ist, sonst (Entwurf|None, None)."""
    from sqlalchemy import select
    from app.config import get_settings
    from app.models import VideoDraft
    d = db.scalars(select(VideoDraft).where(VideoDraft.day == day)).first()
    if not d or d.status != "rendered" or not d.video_file:
        return d, None
    path = Path(get_settings().video_output_dir) / Path(d.video_file).name
    return d, (path if path.is_file() else None)


# ── Plattformen ─────────────────────────────────────────────────────────────

def mastodon_video(settings, path: Path, text: str, alt: str) -> str:
    from mastodon import Mastodon
    m = Mastodon(api_base_url=settings.mastodon_api_base_url, access_token=settings.mastodon_access_token,
                 request_timeout=300)
    media = m.media_post(str(path), mime_type="video/mp4", description=alt[:1500], synchronous=True)
    status = m.status_post(text[:MASTODON_MAX], media_ids=[media["id"]], language="de")
    return status.get("url") or str(status.get("id"))


def _bsky_blob_via_service(client, session: dict, path: Path) -> dict:
    """Empfohlener Weg: Video-Dienst von Bluesky (verarbeitet das Video vor), Blob ueber Job-Status abholen."""
    pds = pds_endpoint(session)
    auth = client.get(f"{pds}/xrpc/com.atproto.server.getServiceAuth",
                      headers={"Authorization": f"Bearer {session['accessJwt']}"},
                      params={"aud": f"did:web:{urlparse(pds).hostname}", "lxm": "com.atproto.repo.uploadBlob",
                              "exp": int(time.time()) + 1800})
    auth.raise_for_status()
    r = client.post(f"{BSKY_VIDEO}/xrpc/app.bsky.video.uploadVideo",
                    params={"did": session["did"], "name": f"{path.stem}-{int(time.time())}.mp4"},
                    headers={"Authorization": f"Bearer {auth.json()['token']}", "Content-Type": "video/mp4"},
                    content=path.read_bytes(), timeout=600)
    body = r.json() if r.content else {}
    job = (body.get("jobStatus") or body)
    if r.status_code >= 300 and not job.get("jobId"):
        raise RuntimeError(f"Bluesky-Videodienst {r.status_code}: {str(body)[:300]}")
    if job.get("blob"):
        return job["blob"]
    for _ in range(120):                    # bis zu 10 Minuten
        time.sleep(5)
        s = client.get(f"{BSKY_VIDEO}/xrpc/app.bsky.video.getJobStatus", params={"jobId": job["jobId"]})
        s.raise_for_status()
        js = s.json().get("jobStatus", {})
        if js.get("blob"):
            return js["blob"]
        if js.get("state") == "JOB_STATE_FAILED":
            raise RuntimeError(f"Bluesky-Videoverarbeitung fehlgeschlagen: {js.get('error') or js.get('message')}")
    raise RuntimeError("Bluesky-Videoverarbeitung dauert zu lange")


def bluesky_video(settings, path: Path, text: str, alt: str, client=None) -> str:
    import httpx
    own = client is None
    client = client or httpx.Client(timeout=60)
    try:
        r = client.post(f"{BSKY}/xrpc/com.atproto.server.createSession",
                        json={"identifier": settings.bluesky_handle, "password": settings.bluesky_app_password})
        r.raise_for_status()
        session = r.json()
        try:
            blob = _bsky_blob_via_service(client, session, path)
        except Exception as e:              # Rueckfall: direkt zum PDS hochladen (laut Doku ebenfalls zulaessig)
            logger.warning("Bluesky-Videodienst nicht nutzbar (%s), lade direkt hoch", str(e)[:200])
            up = client.post(f"{pds_endpoint(session)}/xrpc/com.atproto.repo.uploadBlob",
                             headers={"Authorization": f"Bearer {session['accessJwt']}", "Content-Type": "video/mp4"},
                             content=path.read_bytes(), timeout=600)
            up.raise_for_status()
            blob = up.json()["blob"]
        text = text[:BLUESKY_MAX]
        record = {"$type": "app.bsky.feed.post", "text": text, "langs": ["de"], "facets": facets(text),
                  "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                  "embed": {"$type": "app.bsky.embed.video", "video": blob, "alt": alt[:1000],
                            "aspectRatio": {"width": VIDEO_W, "height": VIDEO_H}}}
        c = client.post(f"{pds_endpoint(session)}/xrpc/com.atproto.repo.createRecord",
                        headers={"Authorization": f"Bearer {session['accessJwt']}"},
                        json={"repo": session["did"], "collection": "app.bsky.feed.post", "record": record})
        c.raise_for_status()
        rkey = c.json()["uri"].rsplit("/", 1)[-1]
        return f"https://bsky.app/profile/{settings.bluesky_handle.lstrip('@')}/post/{rkey}"
    finally:
        if own:
            client.close()


def configured(settings) -> dict:
    return {"mastodon": bool(settings.mastodon_api_base_url and settings.mastodon_access_token),
            "bluesky": bool(settings.bluesky_handle and settings.bluesky_app_password)}


def post_videos(db, settings, day: date, draft, path: Path, state: dict) -> dict:
    """Video auf alle noch offenen, eingerichteten Plattformen; Zustand nach jedem Erfolg speichern."""
    on = configured(settings)
    for p in PLATFORMS:
        if p in state or not on[p]:
            continue
        maxlen = MASTODON_MAX if p == "mastodon" else BLUESKY_MAX
        text = video_text(day, draft.title, maxlen)
        alt = alt_text(day, draft.script_text, 1500 if p == "mastodon" else 1000)
        try:
            url = (mastodon_video if p == "mastodon" else bluesky_video)(settings, path, text, alt)
            state[p] = {"art": "video", "url": url, "zeit": datetime.now(timezone.utc).isoformat()}
            save_state(db, day, state)
            logger.info("%s: Video gepostet %s", p, url)
        except Exception:
            logger.exception("%s: Video-Post fehlgeschlagen, naechster Lauf versucht es erneut", p)
    return state


def now_hour() -> int:
    return datetime.now(TZ).hour


def presseschau_day() -> date:
    return datetime.now(TZ).date() - timedelta(days=1)
