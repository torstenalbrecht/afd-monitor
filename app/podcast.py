"""Podcast zum Wochenbericht: selbst eingesprochen, ohne KI.

Ablauf (alles unter /admin/redaktion, nichts automatisch):
1. "Sprechfassung erstellen" fuer eine Woche: Hoertext aus denselben Datenbank-Zahlen wie der Wochenbericht
   (app.blog.weekly.collect). Stellen in [eckigen Klammern] sind Regieanweisungen fuer dich und muessen vor der
   Freigabe raus.
2. Text bearbeiten, einsprechen, MP3 hochladen. Beim Hochladen werden alle Metadaten der Datei entfernt (ID3/APE:
   Geraet, Software, ggf. Name) und nur Titel, Sendung und Autor neu gesetzt.
3. Freigeben: erst dann erscheint die Folge unter /podcast, im Feed /podcast/feed.xml und als Transkript.

Audio liegt in PODCAST_DIR (Volume ./data/podcast), nicht in der Datenbank. Ausgeliefert wird mit Byte-Ranges
(Apple Podcasts verlangt das). Kein Tracking: keine Zaehl-Pixel, keine Weiterleitung ueber Messdienste.
"""
import hashlib
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

logger = logging.getLogger(__name__)
router = APIRouter()
_templates: Optional[Jinja2Templates] = None

MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember")
WOCHENTAGE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
WOERTER_PRO_MINUTE = 130
REGIE = re.compile(r"\[[^\]\n]{0,400}\]")
PODCAST_GUID_NS = uuid.UUID("ead4c236-bf58-58c6-a2c6-a6b28d128cb6")   # Podcasting 2.0: podcast:guid
CHUNK = 256 * 1024


def init(templates: Jinja2Templates) -> APIRouter:
    global _templates
    _templates = templates
    return router


def _session():
    from app.db import SessionLocal
    return SessionLocal()


def _settings():
    from app.config import get_settings
    return get_settings()


def _site() -> str:
    return _settings().site_url.rstrip("/")


def _now():
    return datetime.now(timezone.utc)


def _dir() -> Path:
    p = Path(_settings().podcast_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def enabled() -> bool:
    return bool(_settings().podcast_enabled)


def slug_for(monday: date) -> str:
    y, w, _ = monday.isocalendar()
    return f"kw{w:02d}-{y}"


def _datum(d: date, wochentag: bool = False) -> str:
    s = f"{d.day}. {MONATE[d.month - 1]} {d.year}"
    return f"{WOCHENTAGE[d.weekday()]}, {s}" if wochentag else s


def dauer(sek: Optional[int]) -> str:
    if not sek:
        return ""
    m, s = divmod(int(sek), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def minuten(text: str) -> float:
    return round(len(REGIE.sub("", text or "").split()) / WOERTER_PRO_MINUTE, 1)


# ── Sprechfassung (ohne KI, nur Zahlen aus der Datenbank) ─────────────────────

def _n(n) -> str:
    return f"{int(n):,}".replace(",", ".")


def _pct(jetzt: int, vorher: int) -> str:
    pct = round((jetzt - vorher) / vorher * 100)
    return "ungefähr so viele wie" if pct == 0 else f"{abs(pct)} Prozent {'mehr' if pct > 0 else 'weniger'} als"


def _vergleich(jetzt: int, vorher: int) -> str:
    return f" Das sind {_pct(jetzt, vorher)} in der Vorwoche." if vorher else ""


def _wort(k: str) -> str:
    """Stichwoerter sind kleingeschrieben gespeichert: lesbar machen ("afd-verbot" -> "AfD-Verbot")."""
    teile = [("AfD" + t[3:]) if t.startswith("afd") else t[:1].upper() + t[1:] for t in k.split("-")]
    return "-".join(teile)


def _aufzaehlung(teile: list) -> str:
    teile = [t for t in teile if t]
    if len(teile) <= 1:
        return "".join(teile)
    return ", ".join(teile[:-1]) + " und " + teile[-1]


def sprechfassung(f: dict) -> dict:
    """Hoertext aus weekly.collect(). Kurze Saetze, keine Links, keine Tabellen, Zahlen ausgeschrieben lesbar.
    Wortgleich verbreitete AfD-Texte werden bewusst NICHT vorgelesen (keine Verstaerkung), nur gezaehlt."""
    y, w, _ = f["iso"]
    von, bis = f["monday"], f["sunday"]
    top = _wort(f["keywords"][0][0]) if f["keywords"] else None
    title = f"KW {w}/{y}: {_n(f['total'])} Beiträge" + (f", Thema „{top}“ vorn" if top else "")
    description = (f"Was AfD-Kanäle vom {von:%d.%m.} bis {bis:%d.%m.%Y} öffentlich verbreitet haben: "
                   f"{_n(f['total'])} Beiträge, {f['cluster_total']} Fälle wortgleicher Verbreitung"
                   + (f", meistgenanntes Thema „{top}“" if top else "") + ". Alle Zahlen mit Quellen auf afd-monitor.de.")
    P = []
    P.append(f"Hallo und willkommen zum Wochenbericht des AfD-Monitors. Heute geht es um die Kalenderwoche {w}, "
             f"von {_datum(von, True)} bis {_datum(bis, True)}.")
    P.append("[Optional: ein, zwei Sätze persönlicher Einstieg – was ist dir diese Woche aufgefallen?]")
    s = f"In dieser Woche hat der Monitor {_n(f['total'])} öffentliche Beiträge von AfD-Kanälen erfasst."
    s += _vergleich(f["total"], f["prev"])
    if f["groups"]:
        g = [(name.replace("/", " und "), n) for name, n in f["groups"]]
        s += f" Die meisten kamen über {g[0][0]}, nämlich {_n(g[0][1])}"
        rest = [f"{name} mit {_n(n)}" for name, n in g[1:4]]
        s += (", danach " + _aufzaehlung(rest) + ".") if rest else "."
    P.append(s)

    if f["keywords"]:
        k = f["keywords"]
        s = f"Das häufigste Thema war {_wort(k[0][0])} mit {_n(k[0][1])} Beiträgen"
        s += f", {_pct(k[0][1], k[0][2])} in der Vorwoche." if k[0][2] else "."
        weitere = [f"{_wort(name)} mit {_n(n)}" for name, n, _p in k[1:5]]
        if weitere:
            s += " Danach folgen " + _aufzaehlung(weitere) + "."
        P.append(s)
        P.append("[Hier kurz einordnen: Was steckt hinter dem Spitzenthema, welcher Anlass? Bitte nicht wörtlich aus "
                 "AfD-Beiträgen vorlesen.]")

    if f["cluster_total"]:
        s = (f"Wortgleiche Verbreitung: {_n(f['cluster_total'])} Texte liefen in derselben Fassung über mindestens "
             f"zwei Kanäle, {_n(f['alerts'])} davon über drei oder mehr.")
        if f["clusters"]:
            c = f["clusters"][0]
            s += f" Der größte Fall: ein Text auf {c.source_count} Kanälen in {c.post_count} Beiträgen."
        P.append(s)
        P.append("[Optional: worum ging es in diesem Text – in deinen Worten, nicht vorlesen.]")
    else:
        P.append("Wortgleiche Texte über mehrere Kanäle hat der Monitor in dieser Woche nicht erkannt.")

    if f["channels"]:
        P.append("Am aktivsten waren " + _aufzaehlung([f"{ch} mit {_n(n)} Beiträgen" for ch, n in f["channels"][:3]]) + ".")
    if f["regions"]:
        P.append("Nach Bundesländern lagen " + _aufzaehlung([f"{name} mit {_n(n)}" for name, n in f["regions"][:3]])
                 + " vorn.")

    P.append(f"Aus den Parlamenten kamen {_n(f['parl'])} Dokumente aus Bundestag und Landtagen, aus Stadt- und "
             f"Gemeinderäten {_n(f['council'])} neue Vorlagen. {_n(f['viral'])} Beiträge hatten eine auffällig "
             f"hohe Reichweite.")

    if f["fc_total"]:
        s = f"Unabhängige Redaktionen haben {_n(f['fc_total'])} neue Faktenchecks veröffentlicht"
        if f["faktenchecks"]:
            t, _url, q = f["faktenchecks"][0]
            s += f", zum Beispiel {q} zu „{t}“"
        P.append(s + ".")

    P.append("Alle Zahlen, die Quellen und wie wir zählen, findest du auf afd-monitor Punkt de. Automatische "
             "Erkennungen sind Hinweise, keine Urteile. Wenn dir der Monitor hilft, erzähl anderen davon. "
             "Demokratie braucht Transparenz. Bis nächste Woche.")
    return {"title": title, "description": description, "script": "\n\n".join(P)}


def entwurf_anlegen(db, monday: date):
    """Legt die Folge zur Woche an (oder gibt die vorhandene zurueck)."""
    from app.blog import weekly
    from app.models import PodcastEpisode
    monday -= timedelta(days=monday.weekday())
    ep = db.scalar(select(PodcastEpisode).where(PodcastEpisode.week == monday))
    if ep:
        return ep, False
    t = sprechfassung(weekly.collect(db, monday))
    ep = PodcastEpisode(slug=slug_for(monday), week=monday, title=t["title"], description=t["description"],
                        script=t["script"], status="draft")
    db.add(ep)
    db.commit()
    return ep, True


def letzte(db, n: int = 8) -> list:
    from app.models import PodcastEpisode
    return list(db.scalars(select(PodcastEpisode).order_by(PodcastEpisode.week.desc()).limit(n)))


def veroeffentlicht(db, n: int = 200) -> list:
    from app.models import PodcastEpisode
    return list(db.scalars(select(PodcastEpisode).where(PodcastEpisode.status == "published",
                                                         PodcastEpisode.audio_file.is_not(None))
                           .order_by(PodcastEpisode.week.desc()).limit(n)))


def pruefen(ep) -> list:
    """Was einer Freigabe im Weg steht."""
    fehler = []
    if not ep.audio_file:
        fehler.append("Es ist noch keine Audiodatei hochgeladen.")
    for feld, name in ((ep.title, "Titel"), (ep.description, "Shownotes"), (ep.script, "Sprechfassung")):
        if REGIE.search(feld or ""):
            fehler.append(f"{name} enthält noch Regieanweisungen in [eckigen Klammern].")
    if not (ep.title or "").strip():
        fehler.append("Der Titel fehlt.")
    return fehler


# ── Audio: Upload, Metadaten, Auslieferung mit Byte-Ranges ─────────────────────

def _mp3_pruefen_und_saeubern(path: Path, title: str) -> int:
    """Wirft ValueError, wenn es kein MP3 ist. Entfernt alle Metadaten, setzt nur Titel/Sendung/Autor. -> Sekunden"""
    from mutagen import apev2, id3
    from mutagen.mp3 import MP3, HeaderNotFoundError
    try:
        info = MP3(str(path)).info
    except (HeaderNotFoundError, Exception) as exc:   # noqa: BLE001 -- jede kaputte Datei gilt als "kein MP3"
        raise ValueError("Die Datei ist kein lesbares MP3.") from exc
    if not info.length or info.length < 5:
        raise ValueError("Die Aufnahme ist kürzer als 5 Sekunden.")
    id3.delete(str(path), delete_v1=True, delete_v2=True)
    try:
        apev2.delete(str(path))
    except Exception:   # noqa: BLE001 -- keine APE-Tags vorhanden
        pass
    s = _settings()
    tags = id3.ID3()
    tags.add(id3.TIT2(encoding=3, text=title[:250]))
    tags.add(id3.TALB(encoding=3, text=s.podcast_title))
    tags.add(id3.TPE1(encoding=3, text=s.podcast_author))
    tags.add(id3.TCON(encoding=3, text="Podcast"))
    tags.save(str(path), v2_version=3)
    return int(round(info.length))


async def audio_speichern(ep, upload: UploadFile) -> None:
    max_bytes = int(_settings().podcast_max_mb) * 1024 * 1024
    name = (upload.filename or "").lower()
    if not name.endswith(".mp3"):
        raise ValueError("Bitte als MP3 hochladen (.mp3).")
    d = _dir()
    tmp = d / f".upload-{uuid.uuid4().hex}.mp3"
    h, size = hashlib.sha256(), 0
    try:
        with open(tmp, "wb") as out:
            while True:
                chunk = await upload.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError(f"Die Datei ist größer als {_settings().podcast_max_mb} MB.")
                h.update(chunk)
                out.write(chunk)
        sek = _mp3_pruefen_und_saeubern(tmp, ep.title)
        ziel = d / f"{ep.slug}-{h.hexdigest()[:10]}.mp3"
        os.replace(tmp, ziel)
    finally:
        if tmp.exists():
            tmp.unlink()
    alt = ep.audio_file
    ep.audio_file, ep.audio_type = ziel.name, "audio/mpeg"
    ep.audio_bytes, ep.duration_s = ziel.stat().st_size, sek
    ep.updated_at = _now()
    if alt and alt != ziel.name:
        try:
            (d / alt).unlink()
        except FileNotFoundError:
            pass


def _datei(name: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]{1,120}\.mp3", name or ""):
        raise HTTPException(404)
    p = _dir() / name
    if not p.is_file():
        raise HTTPException(404)
    return p


def ausliefern(request: Request, path: Path, media_type: str = "audio/mpeg", cache: str = "public, max-age=86400"):
    size = path.stat().st_size
    headers = {"Accept-Ranges": "bytes", "Cache-Control": cache, "Content-Type": media_type}
    start, end, status = 0, size - 1, 200
    rng = request.headers.get("range")
    if rng:
        m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", rng)
        if not m or (not m.group(1) and not m.group(2)):
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        if m.group(1):
            start = int(m.group(1))
            end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
        else:
            start, end = max(0, size - int(m.group(2))), size - 1
        if start > end or start >= size:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers)

    def stream():
        with open(path, "rb") as fh:
            fh.seek(start)
            rest = end - start + 1
            while rest > 0:
                data = fh.read(min(CHUNK, rest))
                if not data:
                    break
                rest -= len(data)
                yield data
    return StreamingResponse(stream(), status_code=status, headers=headers, media_type=media_type)


# ── Oeffentlich: Seite, Folge, Transkript, Feed, Audio ─────────────────────────

def _absaetze(text: str) -> list:
    return [" ".join(p.split()) for p in re.split(r"\n\s*\n", REGIE.sub("", text or "")) if p.strip()]


def _ctx_basis() -> dict:
    s = _settings()
    return {"podcast_title": s.podcast_title, "apple_url": s.podcast_apple_url, "spotify_url": s.podcast_spotify_url,
            "feed_url": f"{_site()}/podcast/feed.xml", "dauer": dauer}


@router.get("/podcast", response_class=HTMLResponse)
def podcast_seite(request: Request):
    db = _session()
    try:
        folgen = veroeffentlicht(db, 100)
    finally:
        db.close()
    return _templates.TemplateResponse(request, "podcast.html", {**_ctx_basis(), "folgen": folgen})


@router.get("/podcast/feed.xml")
def podcast_feed():
    db = _session()
    try:
        folgen = veroeffentlicht(db)
    finally:
        db.close()
    return Response(feed_xml(folgen), media_type="application/rss+xml; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=900"})


@router.api_route("/podcast/audio/{name}", methods=["GET", "HEAD"])
def podcast_audio(request: Request, name: str):
    from app.models import PodcastEpisode
    db = _session()
    try:
        ep = db.scalar(select(PodcastEpisode).where(PodcastEpisode.audio_file == name,
                                                    PodcastEpisode.status == "published"))
    finally:
        db.close()
    if not ep:
        raise HTTPException(404)
    return ausliefern(request, _datei(name))


def _folge_oeffentlich(slug: str):
    from app.models import PodcastEpisode
    db = _session()
    try:
        ep = db.scalar(select(PodcastEpisode).where(PodcastEpisode.slug == slug, PodcastEpisode.status == "published",
                                                    PodcastEpisode.audio_file.is_not(None)))
    finally:
        db.close()
    if not ep:
        raise HTTPException(404)
    return ep


@router.get("/podcast/{slug}/transkript.txt")
def podcast_transkript(slug: str):
    ep = _folge_oeffentlich(slug)
    text = f"{ep.title}\n\n" + "\n\n".join(_absaetze(ep.script)) + "\n"
    return Response(text, media_type="text/plain; charset=utf-8")


@router.get("/podcast/{slug}", response_class=HTMLResponse)
def podcast_folge(request: Request, slug: str):
    ep = _folge_oeffentlich(slug)
    return _templates.TemplateResponse(request, "podcast_folge.html", {
        **_ctx_basis(), "ep": ep, "absaetze": _absaetze(ep.script), "datum": _datum(ep.week)})


def feed_xml(folgen: list) -> str:
    s, site = _settings(), _site()
    feed = f"{site}/podcast/feed.xml"
    guid = uuid.uuid5(PODCAST_GUID_NS, re.sub(r"^https?://", "", feed).rstrip("/"))
    beschreibung = ("Jede Woche die Zahlen des AfD-Monitors zum Hören: was AfD-Kanäle öffentlich verbreitet haben, "
                    "welche Themen vorn lagen, wo Texte wortgleich über viele Kanäle liefen. Selbst eingesprochen, "
                    "mit Transkript. Quellen und Methodik auf afd-monitor.de.")
    owner = ""
    if s.podcast_owner_email:
        owner = (f"  <itunes:owner><itunes:name>{escape(s.podcast_author)}</itunes:name>"
                 f"<itunes:email>{escape(s.podcast_owner_email)}</itunes:email></itunes:owner>\n"
                 f"  <podcast:locked owner=\"{escape(s.podcast_owner_email)}\">yes</podcast:locked>\n")
    items = []
    for ep in folgen:
        url = f"{site}/podcast/{ep.slug}"
        when = ep.published_at or datetime(ep.week.year, ep.week.month, ep.week.day, tzinfo=timezone.utc)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        notes = f"{ep.description}\n\nTranskript und Quellen: {url}"
        items.append(
            "  <item>\n"
            f"    <title>{escape(ep.title)}</title>\n"
            f"    <link>{escape(url)}</link>\n"
            f"    <guid isPermaLink=\"false\">{ep.id}</guid>\n"
            f"    <pubDate>{format_datetime(when)}</pubDate>\n"
            f"    <description>{escape(notes)}</description>\n"
            f"    <enclosure url=\"{escape(site)}/podcast/audio/{escape(ep.audio_file)}\" length=\"{ep.audio_bytes or 0}\" "
            f"type=\"{escape(ep.audio_type or 'audio/mpeg')}\"/>\n"
            f"    <itunes:duration>{ep.duration_s or 0}</itunes:duration>\n"
            "    <itunes:episodeType>full</itunes:episodeType>\n"
            "    <itunes:explicit>false</itunes:explicit>\n"
            f"    <podcast:transcript url=\"{escape(url)}/transkript.txt\" type=\"text/plain\" language=\"de\"/>\n"
            "  </item>\n")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" '
            'xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
            '<channel>\n'
            f"  <title>{escape(s.podcast_title)}</title>\n"
            f"  <link>{escape(site)}/podcast</link>\n"
            f"  <atom:link href=\"{escape(feed)}\" rel=\"self\" type=\"application/rss+xml\"/>\n"
            f"  <description>{escape(beschreibung)}</description>\n"
            "  <language>de</language>\n"
            f"  <copyright>{escape(s.podcast_author)}</copyright>\n"
            f"  <itunes:author>{escape(s.podcast_author)}</itunes:author>\n"
            f"  <itunes:image href=\"{escape(site)}/static/podcast/cover.jpg\"/>\n"
            f"  <image><url>{escape(site)}/static/podcast/cover.jpg</url><title>{escape(s.podcast_title)}</title>"
            f"<link>{escape(site)}/podcast</link></image>\n"
            "  <itunes:category text=\"News\"><itunes:category text=\"Politics\"/></itunes:category>\n"
            "  <itunes:explicit>false</itunes:explicit>\n"
            "  <itunes:type>episodic</itunes:type>\n"
            f"  <podcast:guid>{guid}</podcast:guid>\n"
            + owner + "".join(items) +
            "</channel>\n</rss>\n")


# ── Admin (unter /admin: AdminProtectionMiddleware) ─────────────────────────────

def _admin_folge(db, slug: str):
    from app.models import PodcastEpisode
    ep = db.scalar(select(PodcastEpisode).where(PodcastEpisode.slug == slug))
    if not ep:
        raise HTTPException(404)
    return ep


@router.post("/admin/redaktion/podcast/neu")
def admin_neu(datum: str = Form(default="")):
    from app.blog.weekly import last_week
    try:
        tag = date.fromisoformat(datum) if datum else last_week()
    except ValueError:
        return RedirectResponse("/admin/redaktion?msg=datum#podcast", status_code=303)
    monday = tag - timedelta(days=tag.weekday())
    if monday > date.today():
        return RedirectResponse("/admin/redaktion?msg=datum#podcast", status_code=303)
    db = _session()
    try:
        ep, _neu = entwurf_anlegen(db, monday)
        slug = ep.slug
    finally:
        db.close()
    return RedirectResponse(f"/admin/redaktion/podcast/{slug}", status_code=303)


@router.get("/admin/redaktion/podcast/{slug}", response_class=HTMLResponse)
def admin_folge(request: Request, slug: str, msg: str = "", grund: str = ""):
    db = _session()
    try:
        ep = _admin_folge(db, slug)
        fehler = pruefen(ep)
        db.expunge(ep)
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_redaktion_podcast.html", {
        **_ctx_basis(), "ep": ep, "msg": msg, "grund": grund[:200], "fehler": fehler, "minuten": minuten(ep.script),
        "max_mb": _settings().podcast_max_mb, "datum": _datum(ep.week), "enabled": enabled()})


@router.post("/admin/redaktion/podcast/{slug}")
def admin_speichern(slug: str, aktion: str = Form(...), title: str = Form(default=""),
                    description: str = Form(default=""), script: str = Form(default="")):
    from app.blog import weekly
    db = _session()
    try:
        ep = _admin_folge(db, slug)
        if aktion == "loeschen":
            if ep.audio_file:
                try:
                    (_dir() / ep.audio_file).unlink()
                except FileNotFoundError:
                    pass
            db.delete(ep)
            db.commit()
            return RedirectResponse("/admin/redaktion?msg=podcast-geloescht#podcast", status_code=303)
        if aktion == "neu_aus_daten":
            t = sprechfassung(weekly.collect(db, ep.week))
            ep.title, ep.description, ep.script = t["title"], t["description"], t["script"]
        elif aktion == "speichern":
            ep.title = " ".join(title.split())[:300] or ep.title
            ep.description = description.strip()[:4000]
            ep.script = script.replace("\r\n", "\n").strip()[:60000]
        if aktion == "veroeffentlichen":
            if pruefen(ep):
                db.commit()
                return RedirectResponse(f"/admin/redaktion/podcast/{slug}?msg=pruefen", status_code=303)
            if ep.status != "published":
                ep.status, ep.published_at = "published", _now()
        elif aktion == "zurueckziehen":
            ep.status = "draft"
        elif aktion not in ("speichern", "neu_aus_daten"):
            raise HTTPException(400)
        ep.updated_at = _now()
        db.commit()
    finally:
        db.close()
    return RedirectResponse(f"/admin/redaktion/podcast/{slug}?msg={aktion}", status_code=303)


@router.post("/admin/redaktion/podcast/{slug}/audio")
async def admin_audio_hochladen(slug: str, audio: UploadFile = File(...)):
    db = _session()
    try:
        ep = _admin_folge(db, slug)
        try:
            await audio_speichern(ep, audio)
        except ValueError as exc:
            db.rollback()
            from urllib.parse import quote
            return RedirectResponse(f"/admin/redaktion/podcast/{slug}?msg=audiofehler&grund={quote(str(exc))}",
                                    status_code=303)
        db.commit()
    finally:
        db.close()
    return RedirectResponse(f"/admin/redaktion/podcast/{slug}?msg=audio", status_code=303)


@router.api_route("/admin/redaktion/podcast/{slug}/audio.mp3", methods=["GET", "HEAD"])
def admin_audio(request: Request, slug: str):
    db = _session()
    try:
        ep = _admin_folge(db, slug)
        name = ep.audio_file
    finally:
        db.close()
    if not name:
        raise HTTPException(404)
    return ausliefern(request, _datei(name), cache="no-store")
