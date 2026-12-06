import hashlib
import html
import os
import re
from typing import Optional
import secrets
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone

import markdown
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

import logging
import socket
import threading

from app import stats

logger = logging.getLogger(__name__)
from app.db import SessionLocal
from app.models import (
    CandidateSource, ChannelStat, DailySummary, MonitoredChannel,
    Post, PostReaction, ProgramDocument, SummaryItem,
)

app = FastAPI(title="AfD-Monitor")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")


def _static_version() -> str:
    """Inhalt der Stylesheet-Datei als Cache-Buster (?v=...) -- Cloudflare/Browser
    laden nach jedem Deploy mit neuem CSS automatisch die neue Datei."""
    # Inhalts-Hash statt Aenderungszeit: mtime bleibt beim Entpacken/Docker-COPY oft alt oder gleich
    import hashlib
    try:
        with open("app/static/style.css", "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:10]
    except OSError:
        return "0"


templates.env.globals["static_v"] = _static_version()


def _social() -> dict:
    """Social-Profile fuer Footer (rel="me") und <meta name="fediverse:creator">."""
    from app.config import get_settings
    c = get_settings()
    return {"mastodon": c.mastodon_link, "bluesky": c.bluesky_link, "instagram": c.instagram_link,
            "x": c.x_link, "creator": c.fediverse_creator_ok}


templates.env.globals["social"] = _social


def _leaks() -> dict:
    """GlobaLeaks-Briefkasten fuer Kopfzeile, Startseite, Kontakt und /hinweis."""
    from app.config import get_settings
    c = get_settings()
    return {"url": c.globaleaks_link, "onion": c.globaleaks_onion_link,
            "on": bool(c.globaleaks_link or c.globaleaks_onion_link)}


templates.env.globals["leaks"] = _leaks


def _http_url(u) -> bool:
    """Links aus fremden Daten (OParl, abgeordnetenwatch) nur ausgeben, wenn sie http(s) sind -- kein javascript: o. ae."""
    return isinstance(u, str) and u.lower().startswith(("https://", "http://"))


templates.env.globals["http_url"] = _http_url


def _source_repo_url() -> str:
    from app.config import get_settings
    u = (get_settings().source_repo_url or "").strip()
    return u if _http_url(u) else ""


templates.env.globals["source_repo_url"] = _source_repo_url


def _triage_overflow() -> bool:
    from app.config import get_settings
    return (get_settings().triage_overflow or "").strip().lower() == "anthropic"


templates.env.globals["triage_overflow"] = _triage_overflow


def _newsletter_on() -> bool:
    from app import newsletter
    return newsletter.enabled()


templates.env.globals["newsletter_on"] = _newsletter_on

ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "")
# Ohne ADMIN_SECRET und ohne Cloudflare Access bleibt /admin GESPERRT. Nur fuer die lokale
# Entwicklung (und die Tests) laesst sich das mit ADMIN_ALLOW_OPEN=1 bewusst abschalten.
ADMIN_ALLOW_OPEN = os.environ.get("ADMIN_ALLOW_OPEN", "").lower() in ("1", "true", "yes")

LOGIN_WINDOW = 15 * 60
LOGIN_MAX_FAILS = 10
_login_fails: dict = defaultdict(list)


# ── Herkunft einer Anfrage ──────────────────────────────────────────────────
# Der Tor-Container leitet Besucher direkt an app:8000 weiter. Dort koennen sie JEDEN Header setzen
# (Host, CF-Connecting-IP, X-Forwarded-For). Ob eine Anfrage ueber Tor kam, entscheidet deshalb die
# Absender-IP der TCP-Verbindung (= IP des Tor-Containers), nie ein Header.
TOR_SERVICE_HOST = os.environ.get("TOR_SERVICE_HOST", "tor")
_tor_ip_cache = {"ip": None, "at": 0.0}


def _tor_ips() -> set:
    now = time.time()
    if now - _tor_ip_cache["at"] > 300:
        try:
            _tor_ip_cache["ip"] = {ai[4][0] for ai in socket.getaddrinfo(TOR_SERVICE_HOST, None)}
        except OSError:
            _tor_ip_cache["ip"] = set()
        _tor_ip_cache["at"] = now
    return _tor_ip_cache["ip"] or set()


def _via_tor(request: Request) -> bool:
    peer = request.client.host if request.client else ""
    if peer and peer in _tor_ips():
        return True
    host = request.headers.get("host", "").split(":")[0].lower()
    return host.endswith(".onion")


def _client_ip(request: Request) -> str:
    """IP fuer Rate-Limits. Ueber Tor gibt es keine echte IP -- alle Tor-Besucher teilen sich einen Eimer."""
    if _via_tor(request):
        return "tor"
    return request.headers.get("CF-Connecting-IP") or (request.client.host if request.client else "?")


def _prune(store: dict, window: float, limit: int = 50000) -> None:
    """Rate-Limit-Speicher klein halten (sonst waechst er mit jeder gefaelschten IP)."""
    if len(store) <= limit:
        return
    cutoff = time.time() - window
    for k in [k for k, v in store.items() if not v or v[-1] < cutoff]:
        store.pop(k, None)
    if len(store) > limit:
        store.clear()


def _session_token(secret: str = None) -> str:
    """Wert des Admin-Cookies: aus dem Passwort abgeleitet, aber nie das Passwort selbst."""
    import hmac
    secret = ADMIN_SECRET if secret is None else secret
    return hmac.new(secret.encode(), b"afd-monitor-admin-session-v1", hashlib.sha256).hexdigest()


def _login_blocked(ip: str) -> bool:
    now = time.time()
    _prune(_login_fails, LOGIN_WINDOW)
    _login_fails[ip] = [t for t in _login_fails[ip] if t > now - LOGIN_WINDOW]
    return len(_login_fails[ip]) >= LOGIN_MAX_FAILS


def _same_origin(request: Request) -> bool:
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site:
        return fetch_site in ("same-origin", "none")
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return True          # alte Clients / curl: kein Browser-CSRF moeglich
    from urllib.parse import urlparse
    host = request.headers.get("host", "").split(":")[0].lower()
    return (urlparse(origin).hostname or "").lower() == host


class AdminProtectionMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if not request.url.path.startswith("/admin"):
            return await call_next(request)
        # Der Tor-Dienst umgeht Cloudflare (und damit Access): Admin dort nicht ausliefern.
        if _via_tor(request) and os.environ.get("ALLOW_ADMIN_ONION") != "1":
            return HTMLResponse("Not found", status_code=404)
        # CSRF: schreibende Admin-Anfragen nur von der eigenen Seite (Browser setzen diese Header selbst)
        if request.method not in ("GET", "HEAD", "OPTIONS") and not _same_origin(request):
            return HTMLResponse("Anfrage von fremder Seite abgelehnt.", status_code=403)
        # Nur ein *gueltig signiertes* Cloudflare-Access-Token gilt (siehe app/cf_access.py)
        token = request.headers.get("Cf-Access-Jwt-Assertion")
        if token:
            from starlette.concurrency import run_in_threadpool
            from app import cf_access
            if await run_in_threadpool(cf_access.verify, token):
                return await call_next(request)
        if ADMIN_SECRET:
            session_token = request.cookies.get("admin_session")
            if session_token and secrets.compare_digest(session_token, _session_token()):
                return await call_next(request)
            if request.method == "POST" and request.url.path == "/admin/login":
                return await call_next(request)
            return HTMLResponse(content=_login_page(), status_code=401)
        if ADMIN_ALLOW_OPEN:
            return await call_next(request)
        return HTMLResponse("Admin-Bereich gesperrt: ADMIN_SECRET oder Cloudflare Access konfigurieren.",
                            status_code=503)


app.add_middleware(AdminProtectionMiddleware)

# ─── Rate-Limiter ──────────────────────────────────────────────────────────
_rate_store: dict = defaultdict(list)
RATE_LIMIT_WINDOW = 60   # Sekunden
RATE_LIMIT_MAX    = 60   # Requests pro Fenster pro IP


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # Nur API-Endpunkte limitieren
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        ip = _client_ip(request)
        now = time.time()
        _prune(_rate_store, RATE_LIMIT_WINDOW)
        window_start = now - RATE_LIMIT_WINDOW
        _rate_store[ip] = [t for t in _rate_store[ip] if t > window_start]
        if len(_rate_store[ip]) >= (RATE_LIMIT_MAX * 10 if ip == "tor" else RATE_LIMIT_MAX):
            from fastapi.responses import JSONResponse
            return JSONResponse(
                {"error": "Zu viele Anfragen. Bitte warten."},
                status_code=429,
                headers={"Retry-After": str(RATE_LIMIT_WINDOW)},
            )
        _rate_store[ip].append(now)
        return await call_next(request)


app.add_middleware(RateLimitMiddleware)


# ─── Security-HTTP-Headers ─────────────────────────────────────────────────
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"]  = "nosniff"
        response.headers["X-Frame-Options"]          = "DENY"
        response.headers["X-XSS-Protection"]         = "1; mode=block"
        response.headers["Referrer-Policy"]           = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"]        = "geolocation=(), microphone=(), camera=()"
        # Nur ueber Cloudflare erreichbar, daher kein HSTS noetig (CF macht das)
        # CSP erlaubt CDN-Scripts (D3, Chart.js) und eigene Ressourcen
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' cdnjs.cloudflare.com cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https:; "
            "connect-src 'self' https://cdn.jsdelivr.net; "
            "font-src 'self'; "
            "frame-ancestors 'none';"
        )
        # Server-Header entfernen
        if "server" in response.headers: del response.headers["server"]
        return response


app.add_middleware(SecurityHeadersMiddleware)


# ─── Eigene Reichweitenmessung (kein Cookie, keine IP-Speicherung; siehe app/stats.py) ──────────
class StatsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        try:
            path = request.url.path
            if (request.method != "GET" or response.status_code != 200
                    or path.startswith(stats.EXCLUDED_PREFIXES)
                    or not response.headers.get("content-type", "").startswith("text/html")
                    or request.headers.get("dnt") == "1" or request.headers.get("sec-gpc") == "1"):
                return response
            host = request.headers.get("host", "").split(":")[0].lower()
            ua = request.headers.get("user-agent", "")
            channel = "bot" if stats.is_bot(ua) else "onion" if host.endswith(".onion") else "web"
            stats.collector.record(
                path, channel, ip=_client_ip(request), ua=ua,
                referer=request.headers.get("referer", ""), ref=request.query_params.get("ref", ""),
                own_hosts={host[4:] if host.startswith("www.") else host, _site_host()})
            if stats.collector.due():
                import asyncio
                asyncio.get_running_loop().run_in_executor(None, _flush_stats)
        except Exception:   # Messung darf nie eine Seite kaputt machen
            pass
        return response


def _site_host() -> str:
    from urllib.parse import urlparse
    from app.seo import SITE
    return (urlparse(SITE).hostname or "").removeprefix("www.")


def _flush_stats():
    db = SessionLocal()
    try:
        stats.collector.flush(db)
    finally:
        db.close()


app.add_middleware(StatsMiddleware)


# ─── CSRF-Schutz ────────────────────────────────────────────────────────────
def _csrf_token(secret: str) -> str:
    return hashlib.sha256(f"{secret}:csrf".encode()).hexdigest()[:32]


def _check_csrf(request: Request) -> bool:
    if not ADMIN_SECRET:
        return True
    token_cookie = request.cookies.get("csrf_token", "")
    token_header = request.headers.get("X-CSRF-Token", "")
    expected = _csrf_token(ADMIN_SECRET)
    return (
        secrets.compare_digest(token_cookie, expected) or
        secrets.compare_digest(token_header, expected)
    )


def _login_page(error: bool = False) -> str:
    err = '<p class="err">Falsches Passwort.</p>' if error else ''
    return f"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AfD-Monitor Admin</title>
<style>
  body{{font-family:-apple-system,sans-serif;display:flex;align-items:center;
       justify-content:center;min-height:100vh;margin:0;background:#f5f5f5;}}
  .box{{background:#fff;padding:2rem;border-radius:10px;box-shadow:0 2px 12px rgba(0,0,0,.1);
        max-width:340px;width:100%;}}
  h1{{font-size:1.1rem;margin:0 0 1.25rem;}}
  input{{width:100%;padding:.5rem .65rem;border:1px solid #ddd;border-radius:6px;
         font-size:.95rem;box-sizing:border-box;margin-bottom:.75rem;}}
  button{{width:100%;padding:.5rem;background:#1d4ed8;color:#fff;border:none;
          border-radius:6px;font-size:.95rem;cursor:pointer;}}
  .err{{color:#b91c1c;font-size:.85rem;margin-bottom:.75rem;}}
</style></head><body>
<div class="box">
  <h1>&#128274; Admin-Bereich</h1>
  {err}
  <form method="post" action="/admin/login">
    <input type="password" name="secret" placeholder="Admin-Passwort" autofocus>
    <button type="submit">Anmelden</button>
  </form>
</div></body></html>"""


@app.post("/admin/login")
async def admin_login(request: Request, secret: str = Form(...)):
    ip = _client_ip(request)
    if _login_blocked(ip):
        return HTMLResponse("Zu viele Fehlversuche. Bitte spaeter erneut.", status_code=429,
                            headers={"Retry-After": str(LOGIN_WINDOW)})
    if ADMIN_SECRET and secrets.compare_digest(secret.encode(), ADMIN_SECRET.encode()):
        _login_fails.pop(ip, None)
        response = RedirectResponse("/admin/channels", status_code=303)
        response.set_cookie(
            "admin_session", _session_token(),
            httponly=True, samesite="lax", secure=True, max_age=86400 * 30,
        )
        response.delete_cookie("csrf_token")          # frueher lesbar und aus dem Passwort abgeleitet
        return response
    _login_fails[ip].append(time.time())
    return HTMLResponse(content=_login_page(error=True), status_code=401)


def get_db() -> Session:
    return SessionLocal()


def _url_to_handle(url: str) -> str:
    m = re.search(r"t\.me/([^/?#]+)", url)
    if m:
        return m.group(1)
    m = re.search(r"youtube\.com/(@[^/?#]+|channel/(UC[\w-]+))", url)
    if m:
        return m.group(2) or m.group(1)
    return url


@app.on_event("startup")
def on_startup():
    if not ADMIN_SECRET:
        import logging as _lg
        from app import cf_access as _cf
        if ADMIN_ALLOW_OPEN:
            _lg.getLogger(__name__).warning("ADMIN_ALLOW_OPEN=1: Admin-Bereich ohne Anmeldung -- nur lokal verwenden!")
        elif not _cf.enabled():
            _lg.getLogger(__name__).warning("Weder ADMIN_SECRET noch Cloudflare Access gesetzt: /admin ist gesperrt.")
    from app.regions import seed_initial_channels
    db = SessionLocal()
    try:
        seed_initial_channels(db)
    finally:
        db.close()


@app.on_event("shutdown")
def on_shutdown():
    try:
        _flush_stats()
    except Exception:
        pass


@app.get("/", response_class=HTMLResponse)
def index(request: Request, bundesland: str = None):
    db = get_db()
    try:
        summaries = list(db.scalars(
            select(DailySummary).where(DailySummary.bundesland == bundesland)
            .order_by(DailySummary.summary_date.desc()).limit(30)
        ))
        available_lands = [r[0] for r in db.execute(
            select(DailySummary.bundesland)
            .where(DailySummary.bundesland.is_not(None))
            .distinct().order_by(DailySummary.bundesland)
        )]
        from app.home import home_tiles
        tiles = home_tiles(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "index.html", {
        "summaries": summaries,
        "current_bundesland": bundesland,
        "available_lands": available_lands,
        "tiles": tiles,
    })


@app.get("/api/stats/bundesland")
def stats_bundesland():
    db = get_db()
    try:
        rows = db.execute(
            select(Post.bundesland, func.count(Post.id).label("n"))
            .where(Post.is_filtered_out.is_(False))
            .where(Post.bundesland.is_not(None))
            .group_by(Post.bundesland)
        ).all()
        total = db.scalar(select(func.count(Post.id)).where(Post.is_filtered_out.is_(False))) or 0
        source_counts = dict(db.execute(
            select(Post.source, func.count(Post.id).label("n"))
            .where(Post.is_filtered_out.is_(False))
            .group_by(Post.source)
        ).all())
        assigned = sum(r.n for r in rows)
        return JSONResponse({
            "counts": {r.bundesland: r.n for r in rows},
            "total": total,
            "by_source": source_counts,
            "unassigned": total - assigned,
        })
    finally:
        db.close()


@app.get("/api/stats/bundesland/{code}/top_channels")
def stats_bundesland_top_channels(code: str, limit: int = 8):
    """Gibt die aktivsten Kanaele fuer ein Bundesland zurueck."""
    db = get_db()
    try:
        rows = db.execute(
            select(Post.channel_or_account, func.count(Post.id).label("n"))
            .where(Post.is_filtered_out.is_(False))
            .where(Post.bundesland == code)
            .group_by(Post.channel_or_account)
            .order_by(func.count(Post.id).desc())
            .limit(limit)
        ).all()
        total_bl = db.scalar(
            select(func.count(Post.id))
            .where(Post.is_filtered_out.is_(False))
            .where(Post.bundesland == code)
        ) or 0
        return JSONResponse({
            "bundesland": code,
            "total": total_bl,
            "channels": [{"name": r.channel_or_account, "count": r.n} for r in rows],
        })
    finally:
        db.close()


@app.get("/summaries/{summary_date}", response_class=HTMLResponse)
def summary_detail(request: Request, summary_date: date, bundesland: str = None):
    db = get_db()
    try:
        summary = db.scalars(select(DailySummary).where(
            DailySummary.summary_date == summary_date,
            DailySummary.bundesland == bundesland,
        )).first()
        if not summary:
            raise HTTPException(404, "Keine Zusammenfassung.")
        posts = list(db.scalars(
            select(Post).join(SummaryItem, SummaryItem.post_id == Post.id)
            .where(SummaryItem.summary_id == summary.id)
            .order_by(Post.published_at.asc())
        ))
        post_ids = [p.id for p in posts]
        reactions_by_post = {}
        if post_ids:
            for r in db.scalars(select(PostReaction).where(PostReaction.post_id.in_(post_ids))):
                reactions_by_post[r.post_id] = r
    finally:
        db.close()
    return templates.TemplateResponse(request, "summary.html", {
        "summary": summary,
        "summary_html": _tc.safe_markdown(summary.summary_text),
        "posts": posts,
        "reactions": reactions_by_post,
    })


@app.get("/trends", response_class=HTMLResponse)
def trends(request: Request):
    db = get_db()
    try:
        rows = db.execute(text("""
            SELECT
                date_trunc('day', published_at)::date AS day,
                unnest(string_to_array(matched_keywords, ',')) AS keyword,
                COUNT(*) AS n
            FROM posts
            WHERE is_filtered_out = false
              AND matched_keywords IS NOT NULL
            GROUP BY 1, 2
            ORDER BY 1 ASC
        """)).all()
    finally:
        db.close()
    days = sorted({str(r.day) for r in rows})
    keywords = sorted({r.keyword.strip() for r in rows})
    by_key = {(str(r.day), r.keyword.strip()): r.n for r in rows}
    datasets = [{"label": kw, "data": [by_key.get((d, kw), 0) for d in days]} for kw in keywords]
    return templates.TemplateResponse(request, "trends.html", {"labels": days, "datasets": datasets})


@app.get("/programme", response_class=HTMLResponse)
def programme(request: Request):
    db = get_db()
    try:
        docs = list(db.scalars(select(ProgramDocument).order_by(ProgramDocument.level, ProgramDocument.title)))
        overview = [{"document": d, "latest_version": d.versions[-1] if d.versions else None} for d in docs]
    finally:
        db.close()
    return templates.TemplateResponse(request, "programme.html", {"overview": overview})


@app.get("/candidates")
def candidates(request: Request):
    # Frueher oeffentlich mit Freigabe-Knoepfen -- jeder konnte so Kanaele aktivieren. Jetzt nur noch im Admin-Bereich.
    return RedirectResponse("/admin/candidates", status_code=301)


def _candidate_handle_error(kind: str, handle: str):
    """Nur Eintraege freigeben, die der jeweilige Sammler auch lesen kann."""
    if kind == "telegram":
        from app.telegram_handles import normalize_handle
        return None if normalize_handle(handle) else (
            f"'{handle}' ist kein Telegram-Kanal (erwartet: t.me-Link oder @Name). Als 'other' pruefen oder verwerfen.")
    # Hostname ohne Punkt erlaubt: interne Compose-Dienste wie http://nitter:8080/<name>/rss
    if kind == "rss" and not re.match(r"^https?://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?(?:/\S*)?$", handle):
        return f"'{handle}' ist keine gueltige Feed-Adresse."
    return None


@app.post("/admin/candidates/{candidate_id}/review")
def review_candidate(
    candidate_id: str,
    decision: str = Form(...),
    bundesland: str = Form(default=""),
    note: str = Form(default=""),
    from_admin: str = Form(default=""),
):
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "Ungueltige Entscheidung")
    db = get_db()
    try:
        c = db.get(CandidateSource, candidate_id)
        if not c:
            raise HTTPException(404, "Nicht gefunden")
        c.status = decision
        c.reviewed_at = datetime.now(timezone.utc)
        if decision == "approved":
            handle = _url_to_handle(c.url)
            bl = bundesland.strip() or None
            err = _candidate_handle_error(c.kind, handle)
            if err:
                db.rollback()
                return HTMLResponse(f"<p>{html.escape(err)}</p><p><a href='/admin/candidates'>Zurueck</a></p>", status_code=400)
            if c.kind == "youtube":
                # YouTube-Collector liest aus YoutubeChannel, nicht aus MonitoredChannel
                from app.models import YoutubeChannel
                if not db.scalars(select(YoutubeChannel).where(YoutubeChannel.channel_id == handle)).first():
                    db.add(YoutubeChannel(
                        channel_id=handle, channel_name=handle.lstrip("@"),
                        bundesland=bl, note=note.strip() or c.reason,
                    ))
                db.commit()
                return RedirectResponse("/admin/candidates", status_code=303)
            existing = db.scalars(
                select(MonitoredChannel)
                .where(MonitoredChannel.kind == c.kind)
                .where(MonitoredChannel.handle == handle)
            ).first()
            if existing:
                existing.active = True
                existing.bundesland = bl
            else:
                db.add(MonitoredChannel(
                    kind=c.kind, handle=handle, bundesland=bl,
                    added_from_candidate_id=c.id,
                    note=note.strip() or c.reason,
                ))
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/candidates", status_code=303)


@app.get("/robots.txt")
def robots_txt():
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /summaries/\n"
        "Allow: /trends\n"
        "Allow: /widerstand\n"
        "Allow: /narrative\n"
        "Allow: /landtage\n"
        "Allow: /kontakt\n"
        "Allow: /hinweis\n"
        "Allow: /abstimmungen\n"
        "Allow: /werbung\n"
        "Allow: /reaktionen\n"
        "Allow: /kommunen\n"
        "Allow: /in-eigener-sache\n"
        "Allow: /methodik\n"
        "Allow: /blog\n"
        "Allow: /statistik\n"
        "Allow: /presse\n"
        "Allow: /unterstuetzen\n"
        "Allow: /bundesland\n"
        "Allow: /thema\n"
        "Allow: /og/\n"
        "Allow: /pgp.asc\n"
        "Allow: /programme\n"
        "Disallow: /admin/\n"
        "Disallow: /newsletter/\n\n"
        "Sitemap: https://afd-monitor.de/sitemap.xml\n"
    )
    return PlainTextResponse(content)


@app.get("/sitemap.xml")
def sitemap_xml():
    from app.seo import build_sitemap, collect_entries
    db = get_db()
    try:
        xml = build_sitemap(collect_entries(db))
    finally:
        db.close()
    return Response(content=xml, media_type="application/xml",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/admin/channels", response_class=HTMLResponse)
def admin_channels(request: Request):
    db = get_db()
    try:
        channels = list(db.scalars(
            select(MonitoredChannel).order_by(MonitoredChannel.kind, MonitoredChannel.handle)
        ))
        stats_by_channel = {}
        for ch in channels:
            rows = list(db.execute(
                select(ChannelStat.recorded_at, ChannelStat.subscriber_count)
                .where(ChannelStat.channel_id == ch.id)
                .order_by(ChannelStat.recorded_at.desc())
                .limit(168)
            ).all())
            if rows:
                stats_by_channel[str(ch.id)] = {
                    "latest": rows[0].subscriber_count,
                    "history": [r.subscriber_count for r in reversed(rows)],
                    "delta": (rows[0].subscriber_count or 0) - (rows[-1].subscriber_count or 0) if len(rows) > 1 else 0,
                }
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_channels.html", {
        "channels": channels, "stats": stats_by_channel,
    })


@app.get("/admin/channels/add", response_class=HTMLResponse)
def admin_channels_add_form(request: Request):
    return templates.TemplateResponse(request, "admin_channels_add.html", {})


@app.post("/admin/channels/add")
def admin_channels_add(
    request: Request,
    kind: str = Form(...),
    handle: str = Form(...),
    bundesland: str = Form(default=""),
    note: str = Form(default=""),
    category: str = Form(default="partei"),
):
    from app import umfeld
    category = umfeld.clean_category(category)
    handle = handle.strip()
    if kind == "telegram" and handle.startswith("http"):
        handle = _url_to_handle(handle)
    if kind == "telegram" and handle.startswith("@"):
        handle = handle[1:]
    if not handle:
        return templates.TemplateResponse(request, "admin_channels_add.html", {
            "error": "Handle/URL darf nicht leer sein."
        })
    db = get_db()
    try:
        existing = db.scalars(
            select(MonitoredChannel)
            .where(MonitoredChannel.kind == kind)
            .where(MonitoredChannel.handle == handle)
        ).first()
        if existing:
            if not existing.active:
                existing.active = True
                existing.bundesland = bundesland.strip() or None
                existing.note = note.strip() or existing.note
                existing.category = category
                db.commit()
                umfeld.apply_channel_category(db, existing)
                return RedirectResponse("/admin/channels", status_code=303)
            return templates.TemplateResponse(request, "admin_channels_add.html", {
                "error": f"'{handle}' wird bereits beobachtet."
            })
        new_ch = MonitoredChannel(
            kind=kind, handle=handle,
            bundesland=bundesland.strip() or None,
            note=note.strip() or None,
            category=category,
        )
        db.add(new_ch)
        db.commit()
        if category == umfeld.UMFELD:
            umfeld.apply_channel_category(db, new_ch)     # schon vorhandene Posts dieses Mediums kennzeichnen
    except Exception as exc:
        return templates.TemplateResponse(request, "admin_channels_add.html", {
            "error": f"Fehler: {exc}"
        })
    finally:
        db.close()
    return RedirectResponse("/admin/channels", status_code=303)


@app.get("/admin/channels/{channel_id}/edit", response_class=HTMLResponse)
def admin_channels_edit_form(request: Request, channel_id: uuid.UUID):
    db = get_db()
    try:
        ch = db.get(MonitoredChannel, channel_id)
        if not ch:
            raise HTTPException(404, "Nicht gefunden")
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_channels_edit.html", {"channel": ch})


@app.post("/admin/channels/{channel_id}/edit")
def admin_channels_edit(
    channel_id: uuid.UUID,
    bundesland: str = Form(default=""),
    note: str = Form(default=""),
    category: str = Form(default="partei"),
):
    from app import umfeld
    db = get_db()
    try:
        ch = db.get(MonitoredChannel, channel_id)
        if not ch:
            raise HTTPException(404, "Nicht gefunden")
        ch.bundesland = bundesland.strip() or None
        ch.note = note.strip() or None
        changed = ch.category != umfeld.clean_category(category)
        ch.category = umfeld.clean_category(category)
        db.commit()
        if changed:
            umfeld.apply_channel_category(db, ch)   # bestehende Posts mitziehen (Umfeld: markieren, Partei: zuruecknehmen)
    finally:
        db.close()
    return RedirectResponse("/admin/channels", status_code=303)


@app.get("/admin/channels/{channel_id}/chart", response_class=HTMLResponse)
def channel_chart(request: Request, channel_id: str):
    db = get_db()
    try:
        ch = db.get(MonitoredChannel, channel_id)
        if not ch:
            raise HTTPException(404, "Kanal nicht gefunden")
    finally:
        db.close()
    return templates.TemplateResponse(request, "channel_chart.html", {"channel": ch})


@app.post("/admin/channels/{channel_id}/toggle")
def toggle_channel(channel_id: str):
    db = get_db()
    try:
        ch = db.get(MonitoredChannel, channel_id)
        if not ch:
            raise HTTPException(404, "Nicht gefunden")
        ch.active = not ch.active
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/channels", status_code=303)


@app.get("/api/channel/{channel_id}/stats")
def channel_stats_api(channel_id: str, days: int = 30):
    from datetime import timedelta
    db = get_db()
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        rows = list(db.execute(
            select(ChannelStat.recorded_at, ChannelStat.subscriber_count)
            .where(ChannelStat.channel_id == channel_id)
            .where(ChannelStat.recorded_at >= cutoff)
            .order_by(ChannelStat.recorded_at.asc())
        ).all())
        return JSONResponse({
            "labels": [r.recorded_at.strftime("%Y-%m-%dT%H:%M") for r in rows],
            "values": [r.subscriber_count for r in rows],
        })
    finally:
        db.close()


@app.get("/admin/candidates", response_class=HTMLResponse)
def admin_candidates(request: Request, status: str = "pending"):
    db = get_db()
    try:
        stmt = select(CandidateSource)
        if status != "all":
            stmt = stmt.where(CandidateSource.status == status)
        candidates_list = list(db.scalars(stmt.order_by(CandidateSource.created_at.desc())))
        counts = {
            s: db.scalar(select(func.count(CandidateSource.id)).where(CandidateSource.status == s))
            for s in ("pending", "approved", "rejected")
        }
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_candidates.html", {
        "candidates": candidates_list, "current_status": status, "counts": counts,
    })


@app.post("/admin/candidates/add")
def admin_candidates_add(
    url: str = Form(...),
    kind: str = Form(...),
    reason: str = Form(default=""),
):
    url = url.strip()
    if not url:
        return RedirectResponse("/admin/candidates", status_code=303)
    db = get_db()
    try:
        if not db.scalars(select(CandidateSource).where(CandidateSource.url == url)).first():
            db.add(CandidateSource(
                url=url, kind=kind,
                reason=reason.strip() or "Manuell eingetragen",
                status="pending",
            ))
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/candidates", status_code=303)


@app.get("/admin/programmes", response_class=HTMLResponse)
def admin_programmes(request: Request):
    db = get_db()
    try:
        docs = list(db.scalars(
            select(ProgramDocument).order_by(ProgramDocument.level, ProgramDocument.title)
        ))
        overview = [
            {"document": d,
             "latest_version": d.versions[-1] if d.versions else None,
             "version_count": len(d.versions)}
            for d in docs
        ]
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_programmes.html", {"overview": overview})


@app.post("/admin/programmes/add")
def admin_programmes_add(
    level: str = Form(...),
    title: str = Form(...),
    url: str = Form(...),
):
    url, title = url.strip(), title.strip()
    if not url or not title:
        return RedirectResponse("/admin/programmes", status_code=303)
    db = get_db()
    try:
        if not db.scalars(select(ProgramDocument).where(ProgramDocument.url == url)).first():
            db.add(ProgramDocument(level=level.strip() or "Bund", title=title, url=url))
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/programmes", status_code=303)


@app.post("/admin/programmes/{doc_id}/delete")
def admin_programmes_delete(doc_id: str):
    db = get_db()
    try:
        doc = db.get(ProgramDocument, doc_id)
        if doc:
            db.delete(doc)
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/programmes", status_code=303)


@app.post("/admin/programmes/{doc_id}/check")
def admin_programmes_check(doc_id: str):
    from app.llm_batch import submit_and_wait
    from app.models import ProgramVersion
    from app.pipeline.program_tracker import _check_source_for_change
    from app.program_sources import ProgramSource
    db = get_db()
    try:
        doc = db.get(ProgramDocument, doc_id)
        if doc:
            source = ProgramSource(level=doc.level, title=doc.title, url=doc.url)
            change = _check_source_for_change(db, source)
            if change:
                results = submit_and_wait([{
                    "custom_id": "manual-check", "model_key": "default", "max_tokens": 400,
                    "system": "Fasse in 2-4 Saetzen sachlich zusammen was sich INHALTLICH veraendert hat. Deutsch, Fliesstext.",
                    "messages": [{"role": "user", "content": change["diff_text"] or "Erstfassung"}],
                }]) if change.get("diff_text") else {}
                db.add(ProgramVersion(
                    document_id=doc.id,
                    content_hash=change["content_hash"],
                    full_text=change["text"],
                    diff_from_previous=change["diff_text"],
                    change_summary=results.get("manual-check"),
                ))
                db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/programmes", status_code=303)


@app.get("/.well-known/atproto-did", response_class=PlainTextResponse)
def atproto_did():
    """Bluesky-Verifizierung der Domain als Handle (alternativ per DNS-TXT _atproto)."""
    from app.config import get_settings
    did = get_settings().bluesky_did_ok
    if not did:
        raise HTTPException(status_code=404, detail="not configured")
    return PlainTextResponse(did)


def _pgp_public_key() -> Optional[str]:
    """Oeffentlicher PGP-Schluessel aus PGP_KEY_FILE. Liefert nur einen *oeffentlichen* Block aus:
    ein versehentlich abgelegter privater Schluessel wird nie ausgeliefert."""
    from app.config import get_settings
    try:
        with open(get_settings().pgp_key_file, "r", encoding="utf-8") as fh:
            txt = fh.read(200_000)
    except OSError:
        return None
    if "BEGIN PGP PUBLIC KEY BLOCK" not in txt or "PRIVATE KEY" in txt:
        return None
    return txt


@app.get("/pgp.asc")
def pgp_asc():
    key = _pgp_public_key()
    if not key:
        raise HTTPException(status_code=404, detail="not configured")
    return Response(key, media_type="application/pgp-keys",
                    headers={"Content-Disposition": 'inline; filename="afd-monitor-pgp.asc"'})


@app.get("/abstimmungen", response_class=HTMLResponse)
def abstimmungen_page(request: Request, parlament: str = ""):
    from app import public_data
    db = get_db()
    try:
        data = public_data.abstimmungen(db, parlament=parlament[:128])
        jobs = public_data.nebeneinkuenfte(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "abstimmungen.html", {"data": data, "jobs": jobs})


@app.get("/reaktionen", response_class=HTMLResponse)
def reaktionen_page(request: Request, tage: int = 7):
    from app import public_data
    db = get_db()
    try:
        d = public_data.reaktionen(db, tage=tage if tage in (1, 7, 30) else 7)
    finally:
        db.close()
    return templates.TemplateResponse(request, "reaktionen.html", {"d": d})


@app.get("/werbung", response_class=HTMLResponse)
def werbung_page(request: Request, tage: int = 90):
    from app import public_data
    db = get_db()
    try:
        d = public_data.werbung(db, tage=max(7, min(tage, 730)))
    finally:
        db.close()
    return templates.TemplateResponse(request, "werbung.html", {"d": d})


@app.get("/kommunen", response_class=HTMLResponse)
def kommunen_page(request: Request, kommune: str = ""):
    from app import public_data
    db = get_db()
    try:
        d = public_data.kommunen(db, kommune=kommune[:256])
    finally:
        db.close()
    return templates.TemplateResponse(request, "kommunen.html", {"d": d})


METHODIK_STAND = "November 2026"


@app.get("/methodik", response_class=HTMLResponse)
def methodik(request: Request):
    from app.config import get_settings
    s = get_settings()
    return templates.TemplateResponse(request, "methodik.html", {
        "methodik_stand": METHODIK_STAND,
        "llm_main_provider": (s.llm_provider or "").lower(),
        "llm_triage_provider": (s.llm_provider_triage or s.llm_provider or "").lower(),
        "triage_overflow": (s.triage_overflow or "").strip().lower() == "anthropic",
        "summary_limits": _summary_limits(),
    })


def _summary_limits() -> tuple:
    try:
        from app.pipeline.summarize import PRIORITY_SHARE, limits
        n, chars = limits()
        return n, chars, int(PRIORITY_SHARE * 100)
    except Exception:
        return 300, 350, 60


# ── Landing-Pages: Bundesland und Thema ─────────────────────────────────────

@app.get("/bundesland", response_class=HTMLResponse)
def land_index_page(request: Request):
    from app.landing import land_index
    db = get_db()
    try:
        items = land_index(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "landing_index.html", {
        "items": items, "base": "/bundesland", "heading": "AfD in den Bundesländern",
        "intro": "Öffentliche Kommunikation der AfD je Bundesland: Kanäle, Themen, Kommunen. Zahl = Beiträge der letzten 30 Tage."})


@app.get("/bundesland/{slug}", response_class=HTMLResponse)
def land_page_route(request: Request, slug: str):
    from app.landing import land_page
    db = get_db()
    try:
        d = land_page(db, slug.lower()[:40])
    finally:
        db.close()
    if not d:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "landing_land.html", {"d": d})


@app.get("/thema", response_class=HTMLResponse)
def theme_index_page(request: Request):
    from app.landing import THEME_INDEX_SIZE, themes
    db = get_db()
    try:
        t = themes(db)
    finally:
        db.close()
    items = sorted(((slug, kw, n) for slug, (kw, n) in t.items()), key=lambda r: -r[2])[:THEME_INDEX_SIZE]
    return templates.TemplateResponse(request, "landing_index.html", {
        "items": items, "base": "/thema", "heading": "Themen",
        "intro": "Die häufigsten Stichwörter in AfD-Kanälen der letzten 90 Tage. Zahl = Beiträge mit diesem Stichwort."})


@app.get("/thema/{slug}", response_class=HTMLResponse)
def theme_page_route(request: Request, slug: str):
    from app.landing import theme_page
    db = get_db()
    try:
        d = theme_page(db, slug.lower()[:60])
    finally:
        db.close()
    if not d:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "landing_theme.html", {"d": d})


@app.get("/og/bundesland/{slug}.png")
def og_land(slug: str):
    from app import og
    from app.landing import land_page
    db = get_db()
    try:
        d = land_page(db, slug.lower()[:40])
    finally:
        db.close()
    if not d:
        raise HTTPException(404)
    return _png(og.render(f"AfD in {d['name']}: was öffentlich gesagt wird", "Bundesland",
                          og.fmt(d["counts"]["d30"]), "Beiträge in 30 Tagen"))


@app.get("/og/thema/{slug}.png")
def og_theme(slug: str):
    from app import og
    from app.landing import theme_page
    db = get_db()
    try:
        d = theme_page(db, slug.lower()[:60])
    finally:
        db.close()
    if not d:
        raise HTTPException(404)
    return _png(og.render(f"AfD und „{d['keyword']}“", "Thema", og.fmt(d["counts"]["d30"]), "Beiträge in 30 Tagen"))


@app.get("/presse", response_class=HTMLResponse)
def presse_page(request: Request):
    from app.config import get_settings
    from app.stats_public import public_stats
    cfg = get_settings()
    db = get_db()
    try:
        s = public_stats(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "presse.html", {
        "s": s, "today": datetime.now(timezone.utc).date(), "contact_email": cfg.contact_email,
        "pgp": _pgp_public_key() is not None, "signal": cfg.signal_link})


# ── Vorschaubilder (Open Graph) ─────────────────────────────────────────────

def _png(data: bytes) -> Response:
    return Response(data, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/og/default.png")
def og_default():
    from app import og
    return _png(og.render("Was die AfD öffentlich sagt – belegt, durchsuchbar, offen.", "Unabhängiges Monitoring"))


@app.get("/og/statistik.png")
def og_statistik():
    from app import og
    from app.stats_public import public_stats
    db = get_db()
    try:
        o = public_stats(db)["overview"]
    finally:
        db.close()
    return _png(og.render("Was der AfD-Monitor erfasst: Quellen, Regionen, Themen, Koordination", "Statistik",
                          og.fmt(o["last30"]), "Beiträge in 30 Tagen"))


@app.get("/og/summary/{summary_date}.png")
def og_summary(summary_date: date, bundesland: str = None):
    from app import og
    db = get_db()
    try:
        s = db.scalars(select(DailySummary).where(DailySummary.summary_date == summary_date,
                                                  DailySummary.bundesland == bundesland)).first()
    finally:
        db.close()
    if not s:
        raise HTTPException(404)
    where = f" · {bundesland}" if bundesland else ""
    return _png(og.render(f"Presseschau vom {summary_date:%d.%m.%Y}{where}", "KI-gestützte Tagesauswertung",
                          og.fmt(s.total_count or s.post_count or 0),
                          "Beiträge ausgewertet" if s.total_count else "ausgewertete Beiträge"))


@app.get("/og/blog/{slug}.png")
def og_blog(slug: str):
    from app import og
    from app.blog import store
    db = get_db()
    try:
        p = store.by_slug(db, slug)
    finally:
        db.close()
    if not p:
        raise HTTPException(404)
    return _png(og.render(p.title, f"Blog · {store.KIND_LABEL.get(p.kind, 'Beitrag')} · {p.day:%d.%m.%Y}"))


@app.get("/statistik", response_class=HTMLResponse)
def statistik_page(request: Request):
    from app.stats_public import public_stats
    db = get_db()
    try:
        s = public_stats(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "statistik.html", {"s": s})


@app.get("/api/v1/statistik", tags=["API"])
def api_statistik():
    """Kennzahlen der Seite /statistik als JSON (alle 15 Minuten neu berechnet)."""
    from app.stats_public import public_stats
    db = get_db()
    try:
        s = dict(public_stats(db))
    finally:
        db.close()
    s["generated_at"] = s["generated_at"].isoformat()
    o = dict(s["overview"])
    o["first"] = o["first"].isoformat() if o.get("first") else None
    s["overview"] = o
    return s


@app.get("/admin/daten", response_class=HTMLResponse)
def admin_daten(request: Request):
    from app.stats_public import admin_stats
    db = get_db()
    try:
        d = admin_stats(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_daten.html", {"d": d})


@app.get("/admin/daten/konten")
def admin_daten_konten(request: Request, q: str = "", quelle: str = "", sort: str = "gefunden", format: str = ""):
    """Je Kanal/Account: gefunden, gefiltert, vorgeprueft, recherchiert, Reaktionen. ?format=csv fuer Export."""
    from app.stats_public import account_stats
    q = q.strip()[:80]
    db = get_db()
    try:
        d = account_stats(db, q=q, source=quelle.strip()[:40], sort=sort, limit=5000 if format == "csv" else 300)
    finally:
        db.close()
    if format == "csv":
        import csv
        import io
        buf = io.StringIO()
        cols = ["channel_or_account", "source", "gefunden", "7d", "gefiltert", "vorgeprueft", "ohne_pruefung", "offen",
                "eskaliert", "recherchiert", "relevant", "reaktionen", "quote", "zuletzt"]
        w = csv.writer(buf, delimiter=";")
        w.writerow(cols)
        for r in d["rows"]:
            w.writerow([r["zuletzt"].isoformat() if k == "zuletzt" and r[k] else r[k] for k in cols])
        return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="konten-statistik.csv"'})
    return templates.TemplateResponse(request, "admin_konten.html", {"d": d})


# ── Blog (afd-monitor.de/blog) ──────────────────────────────────────────────

@app.get("/blog", response_class=HTMLResponse)
def blog_index(request: Request, seite: int = 1, tag: str = "", art: str = ""):
    from app.blog import store
    seite = max(1, min(seite, 1000))
    tag = re.sub(r"[^\w-]", "", tag)[:40]
    db = get_db()
    try:
        posts, total = store.published(db, seite, tag, art)
    finally:
        db.close()
    pages = max(1, -(-total // store.PAGE_SIZE))
    return templates.TemplateResponse(request, "blog_list.html", {
        "posts": posts, "seite": seite, "pages": pages, "tag": tag, "art": art if art in store.KIND_LABEL else "",
        "labels": store.KIND_LABEL, "tag_list": store.tag_list})


@app.get("/blog/feed.xml")
def blog_feed():
    from app.blog import store
    from app.seo import SITE
    db = get_db()
    try:
        posts, _ = store.published(db, 1)
    finally:
        db.close()
    items = ""
    for p in posts:
        url = f"{SITE}/blog/{p.slug}"
        when = (p.published_at or datetime(p.day.year, p.day.month, p.day.day, tzinfo=timezone.utc))
        items += (f"  <item><title>{_rss_escape(p.title)}</title><link>{_rss_escape(url)}</link>"
                  f"<guid isPermaLink=\"true\">{_rss_escape(url)}</guid>"
                  f"<pubDate>{when.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>"
                  f"<description>{_rss_escape(p.excerpt or '')}</description></item>\n")
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>\n'
           f'  <title>AfD-Monitor Blog</title>\n  <link>{SITE}/blog</link>\n'
           f'  <description>Tagesberichte und Einordnungen des AfD-Monitors.</description>\n'
           f'  <language>de</language>\n{items}</channel></rss>\n')
    return Response(xml, media_type="application/rss+xml; charset=utf-8")


@app.get("/blog/{slug}", response_class=HTMLResponse)
def blog_post(request: Request, slug: str):
    from app.blog import store
    db = get_db()
    try:
        post = store.by_slug(db, slug)
    finally:
        db.close()
    if not post:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "blog_post.html", {
        "post": post, "body": _tc.safe_markdown(post.body_md), "labels": store.KIND_LABEL,
        "tags": store.tag_list(post.tags), "preview": False})


@app.get("/admin/blog", response_class=HTMLResponse)
def admin_blog(request: Request):
    from app.blog import store
    from app.models import BlogPost
    db = get_db()
    try:
        posts = list(db.scalars(select(BlogPost).order_by(BlogPost.day.desc(), BlogPost.created_at.desc()).limit(200)))
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_blog.html", {"posts": posts, "labels": store.KIND_LABEL})


@app.get("/admin/blog/{slug}", response_class=HTMLResponse)
def admin_blog_preview(request: Request, slug: str):
    from app.blog import store
    db = get_db()
    try:
        post = store.by_slug(db, slug, include_drafts=True)
    finally:
        db.close()
    if not post:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "blog_post.html", {
        "post": post, "body": _tc.safe_markdown(post.body_md), "labels": store.KIND_LABEL,
        "tags": store.tag_list(post.tags), "preview": True})


@app.get("/admin/blog/{slug}/newsletter")
def admin_blog_newsletter(slug: str, format: str = "html"):
    """Versandfertige Fassung eines Beitrags fuer den Newsletter (HTML zum Einfuegen oder reiner Text)."""
    from app.blog import store
    from app.blog.weekly import newsletter_html, newsletter_text
    from app.seo import SITE
    db = get_db()
    try:
        post = store.by_slug(db, slug, include_drafts=True)
    finally:
        db.close()
    if not post:
        raise HTTPException(404)
    url = f"{SITE}/blog/{post.slug}"
    if format == "txt":
        return PlainTextResponse(newsletter_text(post.title, post.body_md, url))
    return HTMLResponse(newsletter_html(post.title, post.body_md, url))


@app.post("/admin/blog/{slug}/{action}")
def admin_blog_action(slug: str, action: str):
    from app.blog import store
    if action not in ("publish", "unpublish", "delete"):
        raise HTTPException(404)
    db = get_db()
    try:
        post = store.by_slug(db, slug, include_drafts=True)
        if not post:
            raise HTTPException(404)
        if action == "delete":
            db.delete(post)
        elif action == "publish":
            if post.status != "published":
                post.published_at = datetime.now(timezone.utc)
            post.status = "published"
        else:
            post.status = "draft"
        post_updated = datetime.now(timezone.utc)
        if action != "delete":
            post.updated_at = post_updated
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/blog", status_code=303)


# ── Newsletter (Double-Opt-in, eigener Mailserver) ───────────────────────────
_nl_hits: dict = defaultdict(list)
NL_WINDOW, NL_MAX = 3600, 5            # hoechstens 5 Anmeldeversuche pro Stunde und IP (nur im Speicher)


def _nl_limited(request: Request) -> bool:
    ip, now = _client_ip(request), time.time()
    _prune(_nl_hits, NL_WINDOW)
    _nl_hits[ip] = [t for t in _nl_hits[ip] if t > now - NL_WINDOW]
    if len(_nl_hits[ip]) >= (NL_MAX * 20 if ip == "tor" else NL_MAX):
        return True
    _nl_hits[ip].append(now)
    return False


def _nl_page(request: Request, state: str = "", status_code: int = 200, token: str = "", sub=None):
    from app import newsletter
    return templates.TemplateResponse(request, "newsletter.html",
                                      {"state": state, "token": token, "nl_on": newsletter.enabled(), "sub": sub},
                                      status_code=status_code)


@app.get("/newsletter", response_class=HTMLResponse)
def newsletter_page(request: Request):
    return _nl_page(request)


@app.post("/newsletter", response_class=HTMLResponse)
def newsletter_subscribe(request: Request, email: str = Form(default=""), website: str = Form(default=""),
                         zustimmung: str = Form(default=""), taeglich: str = Form(default=""),
                         woechentlich: str = Form(default="")):
    from app import newsletter
    if not _same_origin(request):
        return _nl_page(request, "invalid", 403)
    if website:                                   # Honeypot: Menschen sehen das Feld nicht
        return _nl_page(request, "sent")
    if not zustimmung:
        return _nl_page(request, "consent", 400)
    if _nl_limited(request):
        return _nl_page(request, "limit", 429)
    db = get_db()
    try:
        state = newsletter.subscribe(db, email, daily=bool(taeglich), weekly=bool(woechentlich))
    finally:
        db.close()
    return _nl_page(request, state, 400 if state in ("invalid", "nochoice") else 200)


@app.get("/newsletter/bestaetigen/{token}", response_class=HTMLResponse)
def newsletter_confirm(request: Request, token: str):
    from app import newsletter
    db = get_db()
    try:
        ok = newsletter.confirm(db, token[:100])
    finally:
        db.close()
    return _nl_page(request, "confirmed" if ok else "badtoken", 200 if ok else 404)


@app.get("/newsletter/abmelden/{token}", response_class=HTMLResponse)
def newsletter_unsubscribe_page(request: Request, token: str):
    # Nur anzeigen, nicht abmelden: Virenscanner und Link-Vorschauen rufen Links ungefragt auf.
    from app import newsletter
    db = get_db()
    try:
        sub = newsletter.by_token(db, token[:100])
        prefs = {"daily": sub.daily, "weekly": sub.weekly, "active": not sub.unsubscribed_at} if sub else None
    finally:
        db.close()
    if not prefs:
        return _nl_page(request, "badtoken", 404)
    return _nl_page(request, "manage", token=token[:100], sub=prefs)


@app.post("/newsletter/einstellungen/{token}", response_class=HTMLResponse)
def newsletter_prefs(request: Request, token: str, taeglich: str = Form(default=""), woechentlich: str = Form(default="")):
    from app import newsletter
    if not _same_origin(request):
        return _nl_page(request, "invalid", 403)
    db = get_db()
    try:
        state = newsletter.set_prefs(db, token[:100], bool(taeglich), bool(woechentlich))
    finally:
        db.close()
    return _nl_page(request, state, 404 if state == "badtoken" else 200)


@app.post("/newsletter/abmelden/{token}", response_class=HTMLResponse)
def newsletter_unsubscribe(request: Request, token: str):
    """Auch Ziel des One-Click-Abmeldens aus dem Mailprogramm (RFC 8058) -- daher ohne Herkunftspruefung."""
    from app import newsletter
    db = get_db()
    try:
        ok = newsletter.unsubscribe(db, token[:100])
    finally:
        db.close()
    return _nl_page(request, "unsubscribed" if ok else "badtoken", 200 if ok else 404)


@app.get("/admin/newsletter", response_class=HTMLResponse)
def admin_newsletter(request: Request, msg: str = ""):
    from app import newsletter
    db = get_db()
    try:
        st = newsletter.stats(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_newsletter.html", {"st": st, "msg": msg[:300]})


@app.post("/admin/blog/{slug}/newsletter/send")
def admin_newsletter_send(slug: str, test_to: str = Form(default=""), force: str = Form(default="")):
    """Versand eines bestimmten Beitrags; die Empfaenger ergeben sich aus der Art (Tages-/Wochenbericht/Beitrag)."""
    from urllib.parse import quote
    from app import newsletter
    db = get_db()
    try:
        res = newsletter.send_issue(db, slug, test_to=test_to.strip() or None, force=bool(force))
    except Exception as exc:
        res = {"status": "fehler", "hinweis": type(exc).__name__}
    finally:
        db.close()
    msg = ", ".join(f"{k}: {v}" for k, v in res.items())
    return RedirectResponse(f"/admin/newsletter?msg={quote(msg)}", status_code=303)


DONATE_URL = "https://whydonate.com/de/fundraising/afd-monitor-demokratie-braucht-aufmerksamkeit"


@app.get("/unterstuetzen", response_class=HTMLResponse)
def unterstuetzen(request: Request):
    # Plakat-Download erst anzeigen, wenn die Druckvorlage unter app/static/plakat-a4.pdf liegt
    plakat = os.path.isfile(os.path.join(os.path.dirname(__file__), "static", "plakat-a4.pdf"))
    return templates.TemplateResponse(request, "unterstuetzen.html", {"donate_url": DONATE_URL, "plakat": plakat})


@app.get("/in-eigener-sache", response_class=HTMLResponse)
def in_eigener_sache(request: Request):
    return templates.TemplateResponse(request, "in_eigener_sache.html", {})


@app.get("/hinweis", response_class=HTMLResponse)
def hinweis(request: Request):
    if not _leaks()["on"]:
        return RedirectResponse("/kontakt", status_code=302)
    return templates.TemplateResponse(request, "hinweis.html", {
        "on_onion": (request.headers.get("host") or "").split(":")[0].endswith(".onion"),
    })


@app.get("/kontakt", response_class=HTMLResponse)
def kontakt(request: Request):
    from app.config import get_settings
    cfg = get_settings()
    return templates.TemplateResponse(request, "kontakt.html", {
        "pgp_available": _pgp_public_key() is not None,
        "pgp_fingerprint": cfg.pgp_fingerprint_ok,
        "signal_link": cfg.signal_link,
        "signal_username": cfg.signal_username.strip(),
        "contact_email": cfg.contact_email,
    })


@app.get("/impressum", response_class=HTMLResponse)
def impressum(request: Request):
    return templates.TemplateResponse(request, "impressum.html", {})


@app.get("/datenschutz", response_class=HTMLResponse)
def datenschutz(request: Request):
    return templates.TemplateResponse(request, "datenschutz.html", {})



@app.get("/api/posts/{post_id}/export")
def export_post(post_id: str):
    """JSON-Export eines Posts mit vollstaendiger Reaktions-Zeitreihe."""
    from app.pipeline.reactions import export_post_json
    db = get_db()
    try:
        data = export_post_json(db, post_id)
    finally:
        db.close()
    if not data:
        raise HTTPException(404, "Post nicht gefunden")
    return JSONResponse(data)


@app.get("/summaries/{summary_date}/export.csv")
def export_summary_csv_route(summary_date: date, bundesland: str = None):
    """CSV-Export einer Tageszusammenfassung mit allen Reaktionsdaten."""
    from app.pipeline.reactions import export_summary_csv
    db = get_db()
    try:
        csv_content = export_summary_csv(db, summary_date, bundesland)
    finally:
        db.close()
    if not csv_content:
        raise HTTPException(404, "Keine Zusammenfassung fuer dieses Datum")
    filename = f"afd-monitor-{summary_date.isoformat()}.csv"
    return Response(
        content=csv_content.encode("utf-8-sig"),  # BOM fuer Excel-Kompatibilitaet
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/admin/viral-alerts", response_class=HTMLResponse)
def admin_viral_alerts(request: Request):
    """Posts mit aktivem Viral-Alert."""
    from app.pipeline.reactions import get_viral_posts
    db = get_db()
    try:
        rows = get_viral_posts(db, limit=100)
        items = [{"post": post, "reaction": reaction} for post, reaction in rows]
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_viral_alerts.html", {"items": items})



@app.get("/admin/antworten", response_class=HTMLResponse)
def admin_antworten(request: Request):
    """Geschaetzte Anteile problematischer Antworten unter Posts (nur Zaehler, keine Texte/Konten)."""
    from app.pipeline.reply_analysis import MAX_SAMPLE, MIN_SAMPLE, recent_analyses
    db = get_db()
    try:
        items = recent_analyses(db, limit=100)
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_antworten.html",
                                      {"items": items, "max_sample": MAX_SAMPLE, "min_sample": MIN_SAMPLE})


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = "", page: int = 1):
    results = []
    total = 0
    per_page = 20

    if q and len(q.strip()) >= 2:
        db = get_db()
        try:
            # Suchanfrage bereinigen und fuer PostgreSQL aufbereiten
            from sqlalchemy import cast
            from sqlalchemy.dialects.postgresql import TSVECTOR

            # Einfache Wort-Suche: Leerzeichen -> AND-Verknüpfung
            ts_query = " & ".join(
                word.strip() + ":*"
                for word in q.strip().split()
                if word.strip()
            )

            count_stmt = text("""
                SELECT COUNT(*) FROM posts
                WHERE is_filtered_out = false
                AND to_tsvector('german',
                    coalesce(text, '') || ' ' || coalesce(channel_or_account, '')
                ) @@ to_tsquery('german', :query)
            """)
            total = db.scalar(count_stmt, {"query": ts_query}) or 0

            search_stmt = text("""
                SELECT
                    id, source, channel_or_account, bundesland,
                    text, url, published_at, matched_keywords,
                    ts_headline(
                        'german',
                        text,
                        to_tsquery('german', :query),
                        'MaxWords=30, MinWords=10, ShortWord=3,
                         HighlightAll=false, MaxFragments=2,
                         FragmentDelimiter=" … "'
                    ) AS headline
                FROM posts
                WHERE is_filtered_out = false
                AND to_tsvector('german',
                    coalesce(text, '') || ' ' || coalesce(channel_or_account, '')
                ) @@ to_tsquery('german', :query)
                ORDER BY published_at DESC
                LIMIT :limit OFFSET :offset
            """)
            rows = db.execute(search_stmt, {
                "query": ts_query,
                "limit": per_page,
                "offset": (page - 1) * per_page,
            }).mappings().all()
            results = list(rows)
        except Exception as exc:
            logger.warning("Suchfehler: %s", exc)
        finally:
            db.close()

    total_pages = max(1, (total + per_page - 1) // per_page)
    return templates.TemplateResponse(request, "search.html", {
        "q": q,
        "results": results,
        "total": total,
        "page": page,
        "total_pages": total_pages,
        "per_page": per_page,
    })



# ───── Persons ────────────────────────────────────────────────────────────────

@app.get("/persons", response_class=HTMLResponse)
def persons(request: Request, bundesland: str = None):
    from app.models import Person
    db = get_db()
    try:
        stmt = select(Person).where(Person.active.is_(True)).order_by(Person.name)
        if bundesland:
            stmt = stmt.where(Person.bundesland == bundesland)
        persons_list = list(db.scalars(stmt))
        bundeslaender = [r[0] for r in db.execute(
            select(Person.bundesland).where(Person.bundesland.isnot(None)).distinct()
            .order_by(Person.bundesland)
        )]
    finally:
        db.close()
    return templates.TemplateResponse(request, "persons.html", {
        "persons": persons_list,
        "bundeslaender": bundeslaender,
        "current_bundesland": bundesland,
    })


@app.get("/persons/{slug}", response_class=HTMLResponse)
def person_detail(request: Request, slug: str):
    from app.models import Person, YoutubeVideo
    db = get_db()
    try:
        person = db.scalars(select(Person).where(Person.slug == slug)).first()
        if not person:
            raise HTTPException(404, "Person nicht gefunden")
        posts = list(db.scalars(
            select(Post)
            .where(Post.is_filtered_out.is_(False))
            .where(Post.channel_or_account.ilike(f"%{person.twitter_handle or person.telegram_handle or slug}%"))
            .order_by(Post.published_at.desc())
            .limit(20)
        ))
        videos = list(db.scalars(
            select(YoutubeVideo)
            .where(YoutubeVideo.person_id == person.id)
            .order_by(YoutubeVideo.published_at.desc())
            .limit(10)
        ))
    finally:
        db.close()
    return templates.TemplateResponse(request, "person_detail.html", {
        "person": person, "posts": posts, "videos": videos,
    })


# ───── Admin: Persons ─────────────────────────────────────────────────────────

@app.get("/admin/persons", response_class=HTMLResponse)
def admin_persons(request: Request):
    from app.models import Person
    db = get_db()
    try:
        persons_list = list(db.scalars(select(Person).order_by(Person.name)))
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_persons.html", {"persons": persons_list})


@app.post("/admin/persons/add")
def admin_persons_add(
    name: str = Form(...),
    slug: str = Form(...),
    role: str = Form(default=""),
    bundesland: str = Form(default=""),
    party_level: str = Form(default=""),
    telegram_handle: str = Form(default=""),
    twitter_handle: str = Form(default=""),
    youtube_channel_id: str = Form(default=""),
    wikipedia_url: str = Form(default=""),
):
    from app.models import Person
    db = get_db()
    try:
        db.add(Person(
            name=name.strip(),
            slug=slug.strip().lower().replace(" ", "-"),
            role=role.strip() or None,
            bundesland=bundesland.strip() or None,
            party_level=party_level.strip() or None,
            telegram_handle=telegram_handle.strip() or None,
            twitter_handle=twitter_handle.strip() or None,
            youtube_channel_id=youtube_channel_id.strip() or None,
            wikipedia_url=wikipedia_url.strip() or None,
        ))
        db.commit()
    except Exception as exc:
        logger.warning("Person-Fehler: %s", exc)
    finally:
        db.close()
    return RedirectResponse("/admin/persons", status_code=303)


@app.post("/admin/persons/{person_id}/delete")
def admin_persons_delete(person_id: str):
    from app.models import Person
    db = get_db()
    try:
        p = db.get(Person, person_id)
        if p:
            p.active = False
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/persons", status_code=303)


# ───── YouTube ────────────────────────────────────────────────────────────────

@app.get("/youtube", response_class=HTMLResponse)
def youtube_overview(request: Request):
    from app.models import YoutubeVideo, YoutubeChannel
    db = get_db()
    try:
        videos = list(db.scalars(
            select(YoutubeVideo).order_by(YoutubeVideo.published_at.desc()).limit(50)
        ))
        channels = list(db.scalars(
            select(YoutubeChannel).where(YoutubeChannel.active.is_(True))
            .order_by(YoutubeChannel.channel_name)
        ))
    finally:
        db.close()
    return templates.TemplateResponse(request, "youtube.html", {
        "videos": videos, "channels": channels,
    })


@app.get("/admin/youtube", response_class=HTMLResponse)
def admin_youtube(request: Request):
    from app.models import YoutubeChannel
    db = get_db()
    try:
        channels = list(db.scalars(
            select(YoutubeChannel).order_by(YoutubeChannel.channel_name)
        ))
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_youtube.html", {"channels": channels})


@app.post("/admin/youtube/add")
def admin_youtube_add(
    channel_id: str = Form(...),
    channel_name: str = Form(...),
    bundesland: str = Form(default=""),
    note: str = Form(default=""),
):
    from app.models import YoutubeChannel
    db = get_db()
    try:
        if not db.scalars(
            select(YoutubeChannel).where(YoutubeChannel.channel_id == channel_id.strip())
        ).first():
            db.add(YoutubeChannel(
                channel_id=channel_id.strip(),
                channel_name=channel_name.strip(),
                bundesland=bundesland.strip() or None,
                note=note.strip() or None,
            ))
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/youtube", status_code=303)


@app.post("/admin/youtube/{channel_id}/toggle")
def admin_youtube_toggle(channel_id: str):
    from app.models import YoutubeChannel
    db = get_db()
    try:
        ch = db.get(YoutubeChannel, channel_id)
        if ch:
            ch.active = not ch.active
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/youtube", status_code=303)


# ───── Koordinations-Erkennung ────────────────────────────────────────────────

@app.get("/coordination", response_class=HTMLResponse)
def coordination(request: Request, alerts_only: bool = False):
    from app.pipeline.coordination import get_active_clusters
    db = get_db()
    try:
        clusters = get_active_clusters(db, limit=100, alerts_only=alerts_only)
    finally:
        db.close()
    return templates.TemplateResponse(request, "coordination.html", {
        "clusters": clusters, "alerts_only": alerts_only,
    })


# ───── Narrativ-Radar ────────────────────────────────────────────────────────

def _berlin_filter(iso: str, fmt: str = "%d.%m. %H:%M") -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(_BERLIN).strftime(fmt)
    except (TypeError, ValueError):
        return ""


templates.env.filters["berlin"] = _berlin_filter
from app import textclean as _tc
templates.env.filters["plain"] = _tc.html_to_text
templates.env.filters["headline"] = _tc.safe_headline
templates.env.filters["feedlinks"] = _tc.links
templates.env.filters["safe_href"] = _tc.safe_href


def _theme_slug(k):
    from app.landing import theme_slug
    return theme_slug(k or "")


def _land_slug(name):
    from app.landing import LAND_BY_SLUG, _slugify
    s = _slugify(name or "")
    return s if s in LAND_BY_SLUG else ""


templates.env.filters["theme_slug"] = _theme_slug
templates.env.filters["land_slug"] = _land_slug


@app.get("/narrative", response_class=HTMLResponse)
def narrative_page(request: Request, tage: int = 7, refresh: int = 0):
    from app.pipeline.narratives import get_cached
    tage = tage if tage in (1, 3, 7, 14, 30) else 7
    db = get_db()
    try:
        data = get_cached(db, tage, refresh=bool(refresh))
    finally:
        db.close()
    return templates.TemplateResponse(request, "narrative.html", {"data": data, "tage": tage})


@app.get("/api/v1/narrative", tags=["API"])
def api_narrative(tage: int = 7):
    from app.pipeline.narratives import get_cached
    tage = tage if tage in (1, 3, 7, 14, 30) else 7
    db = get_db()
    try:
        return get_cached(db, tage)
    finally:
        db.close()


# ───── Changelog ─────────────────────────────────────────────────────────────

@app.get("/changelog", response_class=HTMLResponse)
def changelog(request: Request):
    from app.models import ChangelogEntry
    db = get_db()
    try:
        entries = list(db.scalars(
            select(ChangelogEntry).order_by(
                ChangelogEntry.release_date.desc(),
                ChangelogEntry.version.desc(),
                ChangelogEntry.created_at.desc(),
            )
        ))
    finally:
        db.close()
    return templates.TemplateResponse(request, "changelog.html", {"entries": entries})


@app.get("/admin/changelog", response_class=HTMLResponse)
def admin_changelog(request: Request):
    from app.models import ChangelogEntry
    db = get_db()
    try:
        entries = list(db.scalars(
            select(ChangelogEntry).order_by(
                ChangelogEntry.release_date.desc(),
                ChangelogEntry.version.desc(),
                ChangelogEntry.created_at.desc(),
            )
        ))
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_changelog.html", {"entries": entries})


@app.post("/admin/changelog/add")
def admin_changelog_add(
    version: str = Form(...),
    release_date: str = Form(...),
    title: str = Form(...),
    description: str = Form(...),
    category: str = Form(...),
):
    from app.models import ChangelogEntry
    from datetime import date as date_type
    db = get_db()
    try:
        db.add(ChangelogEntry(
            version=version.strip(),
            release_date=date_type.fromisoformat(release_date),
            title=title.strip(),
            description=description.strip(),
            category=category.strip(),
        ))
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/changelog", status_code=303)


@app.post("/admin/changelog/{entry_id}/delete")
def admin_changelog_delete(entry_id: str):
    from app.models import ChangelogEntry
    db = get_db()
    try:
        e = db.get(ChangelogEntry, entry_id)
        if e:
            db.delete(e)
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/changelog", status_code=303)



# ═══════════════════════════════════════════════════════════════════════════════
# ARCHIV
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/archiv", response_class=HTMLResponse)
def archiv(request: Request, filter: str = "", page: int = 1):
    per_page = 20
    db = get_db()
    try:
        from sqlalchemy import text as _text
        base_q = """
            SELECT pa.id, pa.post_id, pa.archived_at, pa.screenshot_path,
                   pa.original_url, pa.archive_org_url, pa.is_deleted,
                   pa.deletion_detected_at,
                   p.source, p.channel_or_account, p.text
            FROM post_archives pa
            JOIN posts p ON p.id = pa.post_id
        """
        where = ""
        if filter == "deleted":
            where = "WHERE pa.is_deleted = true"
        elif filter == "screenshot":
            where = "WHERE pa.screenshot_path IS NOT NULL"

        count_q = f"SELECT COUNT(*) FROM post_archives pa JOIN posts p ON p.id = pa.post_id {where}"
        total = db.execute(_text(count_q)).scalar() or 0

        deleted_count = db.execute(_text(
            "SELECT COUNT(*) FROM post_archives WHERE is_deleted = true"
        )).scalar() or 0

        rows = db.execute(_text(
            f"{base_q} {where} ORDER BY pa.archived_at DESC LIMIT :limit OFFSET :offset"
        ), {"limit": per_page, "offset": (page-1)*per_page}).fetchall()

        # In einfache Objekte umwandeln
        class ArchiveRow:
            def __init__(self, row):
                (self.id, self.post_id, self.archived_at, self.screenshot_path,
                 self.original_url, self.archive_org_url, self.is_deleted,
                 self.deletion_detected_at, source, channel, text) = row
                class P:
                    pass
                self.post = P()
                self.post.source = source
                self.post.channel_or_account = channel
                self.post.text = text or ""

        archives = [ArchiveRow(r) for r in rows]
    finally:
        db.close()

    return templates.TemplateResponse(request, "archiv.html", {
        "archives":      archives,
        "total":         total,
        "per_page":      per_page,
        "page":          page,
        "filter":        filter,
        "deleted_count": deleted_count,
    })


# ═══════════════════════════════════════════════════════════════════════════════
# FAKTENCHECKS
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/faktenchecks", response_class=HTMLResponse)
def faktenchecks_page(request: Request, quelle: str = "", page: int = 1):
    per_page = 20
    db = get_db()
    try:
        from sqlalchemy import text as _text

        # Verfügbare Quellen
        quellen = [r[0] for r in db.execute(_text(
            "SELECT DISTINCT quelle FROM faktenchecks ORDER BY quelle"
        )).fetchall()]

        where = "WHERE f.quelle = :quelle" if quelle else ""
        params = {"quelle": quelle} if quelle else {}

        total = db.execute(_text(
            f"SELECT COUNT(*) FROM faktenchecks f {where}"
        ), params).scalar() or 0

        rows = db.execute(_text(f"""
            SELECT f.id, f.titel, f.quelle, f.url, f.published_at,
                   f.summary, f.bewertung,
                   COUNT(pf.post_id) as matched_posts
            FROM faktenchecks f
            LEFT JOIN post_faktenchecks pf ON pf.faktencheck_id = f.id
            {where}
            GROUP BY f.id
            ORDER BY f.published_at DESC NULLS LAST
            LIMIT :limit OFFSET :offset
        """), {**params, "limit": per_page, "offset": (page-1)*per_page}).fetchall()

        class FcRow:
            def __init__(self, r):
                (self.id, self.titel, self.quelle, self.url, self.published_at,
                 self.summary, self.bewertung, self.matched_posts) = r

        checks = [FcRow(r) for r in rows]
    finally:
        db.close()

    return templates.TemplateResponse(request, "faktenchecks.html", {
        "checks":   checks,
        "total":    total,
        "per_page": per_page,
        "page":     page,
        "quelle":   quelle,
        "quellen":  quellen,
    })



# ═══════════════════════════════════════════════════════════════════════════════
# BUNDESTAG
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/landtage", response_class=HTMLResponse)
def landtage(request: Request, land: str = "", page: int = 1):
    from sqlalchemy import func as _func
    from app.collectors.landtag_collector import LANDTAG_FEEDS
    from app.refdata.cities import BUNDESLAENDER
    per_page = 30
    names = {v: k for k, v in BUNDESLAENDER.items()}
    land = land.upper() if land.upper() in names else ""
    page = max(page, 1)
    db = get_db()
    try:
        base = select(Post).where(Post.source.like("landtag\\_%", escape="\\")).where(Post.is_filtered_out.is_(False))
        counts = dict(db.execute(
            select(Post.bundesland, _func.count()).where(Post.source.like("landtag\\_%", escape="\\"))
            .where(Post.is_filtered_out.is_(False)).group_by(Post.bundesland)).all())
        stmt = base.where(Post.bundesland == land) if land else base
        total = db.scalar(select(_func.count()).select_from(stmt.subquery())) or 0
        posts = list(db.scalars(stmt.order_by(Post.published_at.desc()).offset((page - 1) * per_page).limit(per_page)))
    finally:
        db.close()
    has_feed = {f["bundesland"] for f in LANDTAG_FEEDS if f.get("url")}
    laender = [{"code": c, "name": n, "count": int(counts.get(c, 0)), "feed": c in has_feed}
               for n, c in sorted(BUNDESLAENDER.items())]
    return templates.TemplateResponse(request, "landtage.html", {
        "posts": posts, "total": total, "page": page, "per_page": per_page,
        "land": land, "land_name": names.get(land, ""), "laender": laender,
    })


@app.get("/bundestag", response_class=HTMLResponse)
def bundestag(request: Request, typ: str = "", page: int = 1):
    per_page = 30
    db = get_db()
    try:
        from sqlalchemy import func as _func
        stmt = (
            select(Post)
            .where(Post.source == "bundestag")
            .where(Post.is_filtered_out.is_(False))
            .order_by(Post.published_at.desc())
        )
        if typ == "rede":
            stmt = stmt.where(Post.matched_keywords.contains("plenar"))
        elif typ == "drucksache":
            stmt = stmt.where(Post.matched_keywords.contains("drucksache"))
        total = db.scalar(select(_func.count()).select_from(stmt.subquery())) or 0
        posts = list(db.scalars(stmt.offset((page - 1) * per_page).limit(per_page)))
        from app.config import get_settings as _gs
        dip_configured = bool(_gs().dip_api_key)
    finally:
        db.close()
    return templates.TemplateResponse(request, "bundestag.html", {
        "posts": posts, "total": total, "page": page,
        "per_page": per_page, "typ": typ, "dip_configured": dip_configured,
    })


# ═══════════════════════════════════════════════════════════════════════════════
# PERSONEN-VERGLEICH
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/persons/{slug}/vergleich", response_class=HTMLResponse)
def person_vergleich(request: Request, slug: str):
    from app.models import Person
    from datetime import timedelta, timezone
    db = get_db()
    try:
        person = db.scalars(select(Person).where(Person.slug == slug)).first()
        if not person:
            return HTMLResponse("Person nicht gefunden", status_code=404)
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        plenar = list(db.scalars(
            select(Post)
            .where(Post.source == "bundestag")
            .where(Post.published_at >= cutoff)
            .where(Post.is_filtered_out.is_(False))
            .order_by(Post.published_at.desc())
            .limit(20)
        ))
        handles = [h for h in [person.telegram_handle, person.twitter_handle] if h]
        if handles:
            from sqlalchemy import or_
            social = list(db.scalars(
                select(Post)
                .where(Post.source != "bundestag")
                .where(Post.published_at >= cutoff)
                .where(Post.is_filtered_out.is_(False))
                .where(or_(*[Post.channel_or_account.ilike(f"%{h}%") for h in handles]))
                .order_by(Post.published_at.desc())
                .limit(50)
            ))
        else:
            social = []
    finally:
        db.close()
    return templates.TemplateResponse(request, "person_vergleich.html", {
        "person": person, "plenar": plenar, "social": social,
    })


# ═══════════════════════════════════════════════════════════════════════════════
# PERSONEN BEARBEITEN
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/admin/persons/{person_id}/edit", response_class=HTMLResponse)
def admin_persons_edit_get(request: Request, person_id: str):
    from app.models import Person
    db = get_db()
    try:
        person = db.get(Person, person_id)
        if not person:
            return HTMLResponse("Person nicht gefunden", status_code=404)
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_persons_edit.html", {"person": person})


@app.post("/admin/persons/{person_id}/edit")
async def admin_persons_edit_post(
    request: Request,
    person_id: str,
    name:               str = Form(default=""),
    role:               str = Form(default=""),
    bundesland:         str = Form(default=""),
    party_level:        str = Form(default=""),
    telegram_handle:    str = Form(default=""),
    twitter_handle:     str = Form(default=""),
    youtube_channel_id: str = Form(default=""),
    tiktok_handle:      str = Form(default=""),
    wikipedia_url:      str = Form(default=""),
    bio_summary:        str = Form(default=""),
):
    from app.models import Person
    db = get_db()
    try:
        person = db.get(Person, person_id)
        if not person:
            return HTMLResponse("Person nicht gefunden", status_code=404)
        person.name               = name.strip() or person.name
        person.role               = role.strip() or None
        person.bundesland         = bundesland.strip() or None
        person.party_level        = party_level.strip() or None
        person.telegram_handle    = telegram_handle.strip().lstrip("@") or None
        person.twitter_handle     = twitter_handle.strip().lstrip("@") or None
        person.youtube_channel_id = youtube_channel_id.strip() or None
        person.tiktok_handle      = tiktok_handle.strip().lstrip("@") or None
        person.wikipedia_url      = wikipedia_url.strip() or None
        person.bio_summary        = bio_summary.strip() or None
        if person.tiktok_handle:
            from app.config import get_settings as _gs
            _rss = getattr(_gs(), "rssbridge_url", "").rstrip("/")
            if _rss:
                feed_url = f"{_rss}/?action=display&bridge=TikTok&username={person.tiktok_handle}&format=Atom"
                if not db.scalars(select(MonitoredChannel)
                                  .where(MonitoredChannel.handle == feed_url)).first():
                    db.add(MonitoredChannel(kind="rss", handle=feed_url,
                                           bundesland=person.bundesland, active=True,
                                           note=f"Auto: TikTok @{person.tiktok_handle}"))
        db.commit()
    except Exception as exc:
        logger.warning("Person-Edit-Fehler: %s", exc)
        db.rollback()
    finally:
        db.close()
    return RedirectResponse("/admin/persons", status_code=303)


# ═══════════════════════════════════════════════════════════════════════════════
# SOCIAL DRAFT
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/admin/social-draft", response_class=HTMLResponse)
def admin_social_draft(request: Request, datum: str = ""):
    from app.models import DailySummary
    from datetime import date, timedelta
    db = get_db()
    try:
        target = date.today() - timedelta(days=1)
        if datum:
            try: target = date.fromisoformat(datum)
            except ValueError: pass
        summary = db.scalars(
            select(DailySummary)
            .where(DailySummary.summary_date == target)
            .where(DailySummary.bundesland.is_(None))
        ).first()
        dates = []
        for i in range(7):
            d = date.today() - timedelta(days=i)
            if db.scalars(select(DailySummary)
                          .where(DailySummary.summary_date == d)
                          .where(DailySummary.bundesland.is_(None))).first():
                dates.append(d)
    finally:
        db.close()
    HASHTAGS = "#AfD #Monitoring #Demokratie #Journalismus"
    KI_LABEL  = "🤖 KI-generiert (Anthropic Claude) gemäß EU AI Act Art. 50"
    mastodon_text = bluesky_text = x_text = ig_text = ""
    if summary:
        from datetime import timedelta as td
        t = summary.summary_date
        header = (
            f"AfD-Monitor {date.today().strftime('%d.%m.%Y')}\n\n"
            f"Presseschau: AfD und ihr Umfeld "
            f"({(t - td(days=1)).strftime('%-d.')}\u2013"
            f"{t.strftime('%-d. %B %Y')})\n\n"
        )
        for max_len, attr in [(480,"mastodon"),(295,"bluesky"),(280,"x"),(2200,"ig")]:
            ht = "#AfD #Monitoring" if attr == "x" else HASHTAGS
            footer = f"\n\n{KI_LABEL}\n{ht}\nhttps://afd-monitor.de"
            body_max = max_len - len(header) - len(footer) - 3
            body = summary.summary_text[:body_max] + "\u2026" if len(summary.summary_text) > body_max else summary.summary_text
            text = header + body + footer
            if attr == "mastodon": mastodon_text = text
            elif attr == "bluesky": bluesky_text = text
            elif attr == "x": x_text = text
            else: ig_text = text
    return templates.TemplateResponse(request, "admin_social_draft.html", {
        "summary": summary, "target": target, "dates": dates,
        "mastodon_text": mastodon_text, "bluesky_text": bluesky_text,
        "x_text": x_text, "ig_text": ig_text,
    })


@app.post("/admin/social-draft/post")
async def admin_social_post(
    request: Request,
    mastodon_text: str = Form(default=""),
    bluesky_text:  str = Form(default=""),
    post_mastodon: str = Form(default=""),
    post_bluesky:  str = Form(default=""),
):
    from app.config import get_settings
    settings = get_settings()
    results = []
    if post_mastodon and mastodon_text.strip():
        try:
            from mastodon import Mastodon
            m = Mastodon(api_base_url=settings.mastodon_api_base_url,
                         access_token=settings.mastodon_access_token)
            m.status_post(mastodon_text.strip()[:480])
            results.append("\u2705 Mastodon: gepostet")
        except Exception as exc:
            results.append(f"\u274c Mastodon: {exc}")
    if post_bluesky and bluesky_text.strip():
        try:
            import httpx as _httpx
            from datetime import datetime as _dt
            resp = _httpx.post("https://bsky.social/xrpc/com.atproto.server.createSession",
                json={"identifier": settings.bluesky_handle,
                      "password": settings.bluesky_app_password})
            resp.raise_for_status()
            session = resp.json()
            _httpx.post("https://bsky.social/xrpc/com.atproto.repo.createRecord",
                headers={"Authorization": f"Bearer {session['accessJwt']}"},
                json={"repo": session["did"], "collection": "app.bsky.feed.post",
                      "record": {"$type": "app.bsky.feed.post",
                                 "text": bluesky_text.strip()[:295],
                                 "createdAt": _dt.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
                                 "langs": ["de"]}}).raise_for_status()
            results.append("\u2705 Bluesky: gepostet")
        except Exception as exc:
            results.append(f"\u274c Bluesky: {exc}")
    if not post_mastodon and not post_bluesky:
        results.append("\u26a0\ufe0f Keine Plattform ausgewaehlt")
    return templates.TemplateResponse(request, "admin_social_draft.html", {
        "summary": None, "target": None, "dates": [],
        "mastodon_text": mastodon_text, "bluesky_text": bluesky_text,
        "x_text": "", "ig_text": "", "results": results,
    })


# ── Presseschau-Video: Freigabe unter /admin/video (app/video/admin.py) ──
from app.video import admin as _video_admin  # noqa: E402

app.include_router(_video_admin.init(templates))
from app import spenden as _spenden  # noqa: E402
app.include_router(_spenden.init(templates))
from app import security_txt as _security_txt  # noqa: E402
app.include_router(_security_txt.router)


# ═══════════════════════════════════════════════════════════════════════════════
# RSS-FEEDS
# ═══════════════════════════════════════════════════════════════════════════════

def _rss_escape(text: str) -> str:
    t = text or ""
    t = t.replace("&", "&amp;")
    t = t.replace("<", "&lt;")
    t = t.replace(">", "&gt;")
    t = t.replace('"', "&quot;")
    t = t.replace("'", "&apos;")
    return t


@app.get("/feed/presseschau.rss", response_class=Response)
def feed_presseschau(bundesland: str = ""):
    from app.models import DailySummary
    db = get_db()
    try:
        stmt = (select(DailySummary).order_by(DailySummary.summary_date.desc()).limit(30))
        if bundesland:
            stmt = stmt.where(DailySummary.bundesland == bundesland)
        else:
            stmt = stmt.where(DailySummary.bundesland.is_(None))
        summaries = list(db.scalars(stmt))
    finally:
        db.close()
    base = "https://afd-monitor.de"
    bl_label = f" · {bundesland}" if bundesland else ""
    items = ""
    for s in summaries:
        url     = f"{base}/summaries/{s.summary_date.isoformat()}"
        title   = f"Presseschau {s.summary_date.strftime('%d.%m.%Y')}{bl_label}"
        desc    = _rss_escape(s.summary_text[:500] + "…" if len(s.summary_text) > 500 else s.summary_text)
        pubdate = s.summary_date.strftime("%a, %d %b %Y 08:00:00 +0000")
        items  += f"  <item><title>{_rss_escape(title)}</title><link>{_rss_escape(url)}</link>"
        items  += f"<guid isPermaLink=\"true\">{_rss_escape(url)}</guid><pubDate>{pubdate}</pubDate>"
        items  += f"<description>{desc}</description></item>\n"
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>AfD-Monitor Presseschau{bl_label}</title>
  <link>{base}</link>
  <description>Tägliche KI-gestützte Auswertung öffentlicher AfD-Kanäle.</description>
  <language>de</language><ttl>240</ttl>
{items}</channel></rss>'''
    return Response(content=xml, media_type="application/rss+xml; charset=utf-8")


@app.get("/feed/bundestag.rss", response_class=Response)
def feed_bundestag_rss():
    db = get_db()
    try:
        posts = list(db.scalars(
            select(Post).where(Post.source == "bundestag")
            .where(Post.is_filtered_out.is_(False))
            .order_by(Post.published_at.desc()).limit(50)
        ))
    finally:
        db.close()
    base  = "https://afd-monitor.de"
    items = ""
    for p in posts:
        url     = _rss_escape(p.url if _http_url(p.url) else f"{base}/bundestag")
        title   = _rss_escape(p.text[:80].replace("\n", " "))
        desc    = _rss_escape(p.text[:500])
        pubdate = p.published_at.strftime("%a, %d %b %Y %H:%M:%S +0000")
        items  += f"  <item><title>{title}</title><link>{url}</link>"
        items  += f"<guid isPermaLink=\"false\">{base}/bt/{p.id}</guid>"
        items  += f"<pubDate>{pubdate}</pubDate><description>{desc}</description></item>\n"
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>AfD-Monitor Bundestag</title>
  <link>{base}/bundestag</link>
  <description>Plenarreden und Drucksachen der AfD-Fraktion.</description>
  <language>de</language><ttl>360</ttl>
{items}</channel></rss>'''
    return Response(content=xml, media_type="application/rss+xml; charset=utf-8")


def _reaction_total(r) -> int:
    """Summe der Engagement-Zahlen eines PostReaction (Likes, Retweets, Antworten, Zitate)."""
    return sum((getattr(r, k, None) or 0) for k in ("like_count", "retweet_count", "reply_count", "quote_count"))


# Nur fuer Admins: dieselben Daten wie /admin/viral-alerts (frueher oeffentlich unter /feed/viral-alerts.rss)
@app.get("/admin/feed/viral-alerts.rss", response_class=Response)
def feed_viral_alerts_rss():
    from app.models import PostReaction
    db = get_db()
    try:
        alerts = list(db.scalars(
            select(PostReaction)
            .where(PostReaction.is_viral_alert.is_(True))
            .where(PostReaction.alert_reason.isnot(None))
            .order_by(PostReaction.fetched_at.desc()).limit(50)
        ))
    finally:
        db.close()
    base  = "https://afd-monitor.de"
    items = ""
    for a in alerts:
        post = a.post
        if not post: continue
        from urllib.parse import quote as _q
        url     = _rss_escape(post.url if _http_url(post.url) else f"{base}/search?q={_q(post.channel_or_account or '')}")
        title   = _rss_escape(f"Viral-Alert: {post.channel_or_account} — {post.text[:60]}…")
        desc    = _rss_escape(f"Grund: {a.alert_reason}\nReaktionen: {_reaction_total(a)}\n\n{post.text[:300]}")
        pubdate = (a.fetched_at or datetime.now(timezone.utc)).strftime("%a, %d %b %Y %H:%M:%S +0000")
        items  += f"  <item><title>{title}</title><link>{url}</link>"
        items  += f"<guid isPermaLink=\"false\">{base}/viral/{a.id}</guid>"
        items  += f"<pubDate>{pubdate}</pubDate><description>{desc}</description></item>\n"
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>AfD-Monitor Viral-Alerts</title>
  <link>{base}/coordination</link>
  <description>Automatische Alerts bei koordinierten Kampagnen.</description>
  <language>de</language><ttl>60</ttl>
{items}</channel></rss>'''
    return Response(content=xml, media_type="application/rss+xml; charset=utf-8")


# ═══════════════════════════════════════════════════════════════════════════════
# ÖFFENTLICHE JSON-API v1
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/api/v1/summaries", tags=["API"])
def api_summaries(bundesland: str = "", limit: int = 10, offset: int = 0):
    from app.models import DailySummary
    from sqlalchemy import func as _f
    limit = min(limit, 100)
    db = get_db()
    try:
        stmt = select(DailySummary).order_by(DailySummary.summary_date.desc())
        if bundesland:
            stmt = stmt.where(DailySummary.bundesland == bundesland)
        else:
            stmt = stmt.where(DailySummary.bundesland.is_(None))
        total = db.scalar(select(_f.count()).select_from(stmt.subquery()))
        rows  = list(db.scalars(stmt.offset(offset).limit(limit)))
    finally:
        db.close()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [{"date": r.summary_date.isoformat(),
                       "bundesland": r.bundesland, "post_count": r.post_count,
                       "total_count": r.total_count,
                       "summary": r.summary_text,
                       "url": f"https://afd-monitor.de/summaries/{r.summary_date.isoformat()}"}
                      for r in rows]}


@app.get("/api/v1/posts", tags=["API"])
def api_posts(bundesland: str = "", source: str = "",
              q: str = "", limit: int = 20, offset: int = 0):
    from sqlalchemy import func as _f
    limit = min(limit, 100)
    db = get_db()
    try:
        stmt = (select(Post).where(Post.is_filtered_out.is_(False))
                .order_by(Post.published_at.desc()))
        if bundesland: stmt = stmt.where(Post.bundesland == bundesland)
        if source:     stmt = stmt.where(Post.source == source)
        if q:          stmt = stmt.where(Post.text.ilike(f"%{q}%"))
        total = db.scalar(select(_f.count()).select_from(stmt.subquery()))
        rows  = list(db.scalars(stmt.offset(offset).limit(limit)))
    finally:
        db.close()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [{"id": str(r.id), "source": r.source,
                       "channel": r.channel_or_account, "bundesland": r.bundesland,
                       "text": r.text[:500], "url": r.url,
                       "category": r.category or "partei",
                       "published": r.published_at.isoformat() if r.published_at else None}
                      for r in rows]}


@app.get("/api/v1/bundestag", tags=["API"])
def api_bundestag_json(typ: str = "", limit: int = 20, offset: int = 0):
    from sqlalchemy import func as _f
    limit = min(limit, 100)
    db = get_db()
    try:
        stmt = (select(Post).where(Post.source == "bundestag")
                .where(Post.is_filtered_out.is_(False))
                .order_by(Post.published_at.desc()))
        if typ: stmt = stmt.where(Post.channel_or_account == typ)
        total = db.scalar(select(_f.count()).select_from(stmt.subquery()))
        rows  = list(db.scalars(stmt.offset(offset).limit(limit)))
    finally:
        db.close()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [{"id": str(r.id), "type": r.channel_or_account,
                       "text": r.text, "url": r.url,
                       "published": r.published_at.isoformat() if r.published_at else None}
                      for r in rows]}


# Nur fuer Admins (frueher oeffentlich unter /api/v1/viral-alerts)
@app.get("/admin/api/viral-alerts", include_in_schema=False)
def api_viral_alerts_json(limit: int = 20):
    from app.models import PostReaction
    limit = min(limit, 100)
    db = get_db()
    try:
        alerts = list(db.scalars(
            select(PostReaction).where(PostReaction.is_viral_alert.is_(True))
            .order_by(PostReaction.fetched_at.desc()).limit(limit)
        ))
    finally:
        db.close()
    return {"total": len(alerts),
            "items": [{"id": str(a.id),
                       "channel": a.post.channel_or_account if a.post else None,
                       "text": a.post.text[:300] if a.post else None,
                       "url": a.post.url if a.post else None,
                       "reaction_count": _reaction_total(a),
                       "alert_reason": a.alert_reason}
                      for a in alerts]}


@app.get("/api/v1/persons/{slug}/vergleich", tags=["API"])
def api_person_vergleich(slug: str):
    from app.models import Person
    from datetime import timedelta, timezone
    db = get_db()
    try:
        person = db.scalars(select(Person).where(Person.slug == slug)).first()
        if not person:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Person nicht gefunden")
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        plenar = list(db.scalars(
            select(Post).where(Post.source == "bundestag")
            .where(Post.published_at >= cutoff)
            .where(Post.is_filtered_out.is_(False))
            .order_by(Post.published_at.desc()).limit(20)
        ))
        handles = [h for h in [person.telegram_handle, person.twitter_handle] if h]
        if handles:
            from sqlalchemy import or_
            social = list(db.scalars(
                select(Post).where(Post.source != "bundestag")
                .where(Post.published_at >= cutoff)
                .where(Post.is_filtered_out.is_(False))
                .where(or_(*[Post.channel_or_account.ilike(f"%{h}%") for h in handles]))
                .order_by(Post.published_at.desc()).limit(50)
            ))
        else:
            social = []
    finally:
        db.close()
    return {
        "person": {"name": person.name, "slug": person.slug,
                   "role": person.role, "bundesland": person.bundesland},
        "zeitraum": "30 Tage",
        "plenar_count": len(plenar), "social_count": len(social),
        "plenar": [{"type": p.channel_or_account, "text": p.text,
                    "url": p.url, "published": p.published_at.isoformat() if p.published_at else None}
                   for p in plenar],
        "social": [{"source": p.source, "channel": p.channel_or_account,
                    "text": p.text[:300], "url": p.url,
                    "published": p.published_at.isoformat() if p.published_at else None}
                   for p in social],
    }



# ═══════════════════════════════════════════════════════════════════════════════
# PARLAMENTARISCHE ANFRAGEN-ANALYSE
# ═══════════════════════════════════════════════════════════════════════════════

# Teure Analysen (Ollama, DIP-API): Zeitraeume fest, kein Neuberechnen per URL-Parameter, und
# hoechstens eine Berechnung gleichzeitig. Sonst legen ein paar parallele Aufrufe die Seite lahm.
ANFRAGEN_TAGE = (30, 90, 180, 365)
CROSS_TAGE = (30, 90, 180)
_heavy_locks = {"anfragen": threading.Lock(), "cross": threading.Lock()}


class _Busy(Exception):
    pass


def _cached_or_compute(kind: str, get_cached, compute):
    hit = get_cached()
    if hit:
        return hit
    lock = _heavy_locks[kind]
    if not lock.acquire(blocking=False):
        raise _Busy()
    try:
        return get_cached() or compute()
    finally:
        lock.release()


def _busy_response(api: bool):
    msg = "Die Auswertung wird gerade berechnet. Bitte in einer Minute neu laden."
    if api:
        return JSONResponse({"error": msg}, status_code=503, headers={"Retry-After": "60"})
    return HTMLResponse(f"<p>{msg}</p>", status_code=503, headers={"Retry-After": "60"})


@app.get("/anfragen", response_class=HTMLResponse)
def anfragen_analyse_page(request: Request, tage: int = 90):
    from app.pipeline.anfragen_analyse import analyse_anfragen, get_cached_analyse
    tage = tage if tage in ANFRAGEN_TAGE else 90
    db = get_db()
    try:
        analyse = _cached_or_compute("anfragen", lambda: get_cached_analyse(db, tage),
                                     lambda: analyse_anfragen(db, tage=tage))
    except _Busy:
        return _busy_response(False)
    finally:
        db.close()
    return templates.TemplateResponse(request, "anfragen.html", {"analyse": analyse})


@app.get("/api/v1/anfragen", tags=["API"])
def api_anfragen(tage: int = 90):
    """Parlamentarische Anfragen-Analyse als JSON."""
    from app.pipeline.anfragen_analyse import analyse_anfragen, get_cached_analyse
    tage = tage if tage in ANFRAGEN_TAGE else 90
    db = get_db()
    try:
        return _cached_or_compute("anfragen", lambda: get_cached_analyse(db, tage),
                                  lambda: analyse_anfragen(db, tage=tage))
    except _Busy:
        return _busy_response(True)
    finally:
        db.close()


# ═══════════════════════════════════════════════════════════════════════════════
# CROSS-PARTEI-VERGLEICH
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/cross-partei", response_class=HTMLResponse)
def cross_partei_page(request: Request, tage: int = 30):
    from app.pipeline.cross_partei import analyse_cross_partei, get_cached_cross_partei
    tage = tage if tage in CROSS_TAGE else 30
    db = get_db()
    try:
        analyse = _cached_or_compute("cross", lambda: get_cached_cross_partei(db, tage),
                                     lambda: analyse_cross_partei(db, lookback_days=tage))
    except _Busy:
        return _busy_response(False)
    finally:
        db.close()
    return templates.TemplateResponse(request, "cross_partei.html", {"analyse": analyse})


@app.get("/api/v1/cross-partei", tags=["API"])
def api_cross_partei(tage: int = 30):
    """Cross-Partei-Vergleich als JSON."""
    from app.pipeline.cross_partei import analyse_cross_partei, get_cached_cross_partei
    tage = tage if tage in CROSS_TAGE else 30
    db = get_db()
    try:
        return _cached_or_compute("cross", lambda: get_cached_cross_partei(db, tage),
                                  lambda: analyse_cross_partei(db, lookback_days=tage))
    except _Busy:
        return _busy_response(True)
    finally:
        db.close()

@app.get("/admin/health", response_class=HTMLResponse)
def admin_health(request: Request):
    from app.health import build_report
    db = get_db()
    try:
        rep = build_report(db)
    finally:
        db.close()
    return templates.TemplateResponse(request, "admin_health.html", {
        "rep": rep, "now": rep.generated_at,
        "bad_channels": [c for c in rep.channels if c.status in ("warn", "stale")],
        "ok_channels": sum(1 for c in rep.channels if c.status == "ok"),
    })


@app.get("/admin/statistik", response_class=HTMLResponse)
def admin_statistik(request: Request, tage: int = 30):
    tage = tage if tage in (7, 14, 30, 90, 365) else 30
    _flush_stats()                      # aktuelle Zaehler vorher wegschreiben
    db = get_db()
    try:
        rep = stats.report(db, tage)
    finally:
        db.close()
    rep["max_views"] = max([d["views"] for d in rep["daily"]] + [1])
    rep["max_page"] = max([v for _, v in rep["pages"]] + [1])
    return templates.TemplateResponse(request, "admin_statistik.html", {"r": rep, "tage": tage})


@app.get("/healthz")
def healthz():
    return {"status": "ok"}

# Platzhalter damit models.py importiert werden kann

# ═══ Widerstand: Demonstrationen gegen die AfD ═══════════════════════════════
from datetime import timedelta
from zoneinfo import ZoneInfo

_BERLIN = ZoneInfo("Europe/Berlin")
_demo_submit_store: dict = defaultdict(list)
DEMO_SUBMIT_MAX = 5          # Einreichungen
DEMO_SUBMIT_WINDOW = 3600    # pro Stunde und IP (nur im Speicher, nichts wird gespeichert)


def _parse_local_dt(value: str) -> datetime:
    """'2026-10-03T14:00' (Europa/Berlin) -> aware datetime."""
    return datetime.fromisoformat(value).replace(tzinfo=_BERLIN)


def _clean_url(value: str):
    value = (value or "").strip()
    if not value:
        return None
    if not re.match(r"^https?://[^\s]+$", value, re.IGNORECASE) or len(value) > 500:
        return None
    return value


def _city_slug(city: str) -> str:
    from app.widerstand_pages import slugify_city
    return slugify_city(city)


def _demo_to_dict(d) -> dict:
    local = d.starts_at.astimezone(_BERLIN)
    return {
        "id": str(d.id), "title": d.title, "city": d.city, "bundesland": d.bundesland,
        "slug": _city_slug(d.city),
        "lat": d.lat, "lon": d.lon,
        "date": local.strftime("%d.%m.%Y"), "time": local.strftime("%H:%M"),
        "iso": local.isoformat(),
        "meeting_point": d.meeting_point, "organizer": d.organizer,
        "url": d.url, "description": d.description,
    }


@app.get("/widerstand", response_class=HTMLResponse)
def widerstand(request: Request, sent: int = 0):
    return templates.TemplateResponse(request, "widerstand.html", {"sent": bool(sent)})


@app.get("/api/widerstand")
def api_widerstand():
    from app.models import Demonstration
    db = get_db()
    try:
        since = datetime.now(timezone.utc) - timedelta(hours=3)
        rows = db.scalars(
            select(Demonstration)
            .where(Demonstration.status == "approved")
            .where(Demonstration.starts_at >= since)
            .order_by(Demonstration.starts_at)
            .limit(1000)
        ).all()
        return JSONResponse({"events": [_demo_to_dict(r) for r in rows]})
    finally:
        db.close()


def _approved_demos(db, city: str = None, upcoming: bool = True, past_days: int = 0, limit: int = 500):
    """Freigegebene Termine; upcoming=True ab jetzt minus 3 h, sonst die letzten past_days Tage."""
    from app.models import Demonstration
    now = datetime.now(timezone.utc)
    stmt = select(Demonstration).where(Demonstration.status == "approved")
    if city:
        stmt = stmt.where(Demonstration.city == city)
    if upcoming:
        stmt = stmt.where(Demonstration.starts_at >= now - timedelta(hours=3)).order_by(Demonstration.starts_at)
    else:
        stmt = (stmt.where(Demonstration.starts_at < now - timedelta(hours=3))
                .where(Demonstration.starts_at >= now - timedelta(days=past_days))
                .order_by(Demonstration.starts_at.desc()))
    return list(db.scalars(stmt.limit(limit)))


def _demo_cities(db, upcoming_only: bool = False) -> list:
    from app.models import Demonstration
    stmt = select(Demonstration.city).where(Demonstration.status == "approved")
    if upcoming_only:
        stmt = stmt.where(Demonstration.starts_at >= datetime.now(timezone.utc) - timedelta(hours=3))
    return [r[0] for r in db.execute(stmt.distinct())]


@app.get("/widerstand.ics")
def widerstand_ics():
    from app.widerstand_pages import build_ics
    db = get_db()
    try:
        ics = build_ics(_approved_demos(db, limit=1000))
    finally:
        db.close()
    return Response(content=ics, media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=1800",
                             "Content-Disposition": 'inline; filename="widerstand.ics"'})


@app.get("/widerstand/{slug}.ics")
def widerstand_city_ics(slug: str):
    from app.widerstand_pages import build_ics, find_city
    db = get_db()
    try:
        city = find_city(slug, _demo_cities(db))
        if not city:
            raise HTTPException(404)
        ics = build_ics(_approved_demos(db, city=city), cal_name=f"Widerstand {city}")
    finally:
        db.close()
    return Response(content=ics, media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=1800",
                             "Content-Disposition": f'inline; filename="widerstand-{slug}.ics"'})


@app.get("/widerstand/{slug}", response_class=HTMLResponse)
def widerstand_city(request: Request, slug: str):
    """Stadtseite: kommende (und juengst vergangene) Termine einer Stadt mit Event-Markup."""
    from app.widerstand_pages import find_city, jsonld_script, slugify_city
    db = get_db()
    try:
        city = find_city(slug, _demo_cities(db))
        if not city:
            raise HTTPException(404, "Keine Termine fuer diese Stadt")
        upcoming = _approved_demos(db, city=city)
        past = _approved_demos(db, city=city, upcoming=False, past_days=60, limit=20)
        others = sorted({c for c in _demo_cities(db, upcoming_only=True) if c != city})
        bl = next((d.bundesland for d in upcoming + past if d.bundesland), None)
    finally:
        db.close()
    return templates.TemplateResponse(request, "widerstand_city.html", {
        "city": city, "slug": slug, "bundesland": bl,
        "upcoming": [_demo_to_dict(d) for d in upcoming],
        "past": [_demo_to_dict(d) for d in past],
        "others": [(c, slugify_city(c)) for c in others][:30],
        "jsonld": jsonld_script(upcoming),
        "noindex": not upcoming,
    })


@app.post("/widerstand/einreichen")
async def widerstand_submit(
    request: Request,
    title: str = Form(...), city: str = Form(...), starts_at: str = Form(...),
    meeting_point: str = Form(default=""), organizer: str = Form(default=""),
    url: str = Form(default=""), description: str = Form(default=""),
    website: str = Form(default=""),   # Honeypot
):
    from app.models import Demonstration
    from app.refdata.cities import lookup_city
    if website:  # Bot
        return RedirectResponse("/widerstand?sent=1", status_code=303)
    ip = _client_ip(request)
    now = time.time()
    _prune(_demo_submit_store, DEMO_SUBMIT_WINDOW)
    _demo_submit_store[ip] = [t for t in _demo_submit_store[ip] if now - t < DEMO_SUBMIT_WINDOW]
    if len(_demo_submit_store[ip]) >= DEMO_SUBMIT_MAX:
        raise HTTPException(429, "Zu viele Einreichungen. Bitte spaeter erneut versuchen.")
    _demo_submit_store[ip].append(now)
    try:
        dt = _parse_local_dt(starts_at)
    except ValueError:
        raise HTTPException(400, "Ungueltiges Datum")
    if dt < datetime.now(timezone.utc) or dt > datetime.now(timezone.utc) + timedelta(days=366):
        raise HTTPException(400, "Datum muss in der Zukunft (max. 1 Jahr) liegen")
    geo = lookup_city(city)
    db = get_db()
    try:
        db.add(Demonstration(
            title=title.strip()[:200], city=city.strip()[:100],
            lat=geo[0] if geo else None, lon=geo[1] if geo else None,
            bundesland=geo[2] if geo else None,
            starts_at=dt,
            meeting_point=meeting_point.strip()[:200] or None,
            organizer=organizer.strip()[:200] or None,
            url=_clean_url(url), description=description.strip()[:2000] or None,
            status="pending", submitted_by_public=True,
        ))
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/widerstand?sent=1", status_code=303)


@app.get("/admin/widerstand", response_class=HTMLResponse)
def admin_widerstand(request: Request):
    from app.models import Demonstration
    db = get_db()
    try:
        pending = db.scalars(select(Demonstration).where(Demonstration.status == "pending")
                             .order_by(Demonstration.starts_at)).all()
        approved = db.scalars(select(Demonstration).where(Demonstration.status == "approved")
                              .order_by(Demonstration.starts_at.desc()).limit(200)).all()
        ready = sum(1 for d in pending if d.lat is not None)
        return templates.TemplateResponse(request, "admin_widerstand.html", {
            "pending": [(d, _demo_to_dict(d)) for d in pending[:100]],
            "pending_total": len(pending),
            "pending_ready": ready,
            "approved": [(d, _demo_to_dict(d)) for d in approved],
        })
    finally:
        db.close()


@app.post("/admin/widerstand/add")
def admin_widerstand_add(
    title: str = Form(...), city: str = Form(...), starts_at: str = Form(...),
    meeting_point: str = Form(default=""), organizer: str = Form(default=""),
    url: str = Form(default=""), description: str = Form(default=""),
    lat: str = Form(default=""), lon: str = Form(default=""), bundesland: str = Form(default=""),
):
    from app.models import Demonstration
    from app.refdata.cities import lookup_city
    geo = lookup_city(city)
    try:
        la = float(lat.replace(",", ".")) if lat.strip() else (geo[0] if geo else None)
        lo = float(lon.replace(",", ".")) if lon.strip() else (geo[1] if geo else None)
    except ValueError:
        raise HTTPException(400, "Ungueltige Koordinaten")
    db = get_db()
    try:
        db.add(Demonstration(
            title=title.strip()[:200], city=city.strip()[:100], lat=la, lon=lo,
            bundesland=bundesland.strip() or (geo[2] if geo else None),
            starts_at=_parse_local_dt(starts_at),
            meeting_point=meeting_point.strip()[:200] or None,
            organizer=organizer.strip()[:200] or None,
            url=_clean_url(url), description=description.strip()[:2000] or None,
            status="approved",
        ))
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/widerstand", status_code=303)


@app.post("/admin/widerstand/approve-all")
def admin_widerstand_approve_all():
    """Alle offenen Termine mit bekannten Koordinaten freigeben (z.B. nach einem Import)."""
    from app.models import Demonstration
    from sqlalchemy import update
    db = get_db()
    try:
        db.execute(update(Demonstration)
                   .where(Demonstration.status == "pending")
                   .where(Demonstration.lat.is_not(None))
                   .where(Demonstration.submitted_by_public.is_not(True))   # Einreichungen von aussen einzeln pruefen
                   .values(status="approved"))
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/widerstand", status_code=303)


@app.post("/admin/widerstand/{demo_id}/{action}")
def admin_widerstand_action(demo_id: str, action: str, lat: str = Form(default=""),
                            lon: str = Form(default="")):
    from app.models import Demonstration
    if action not in ("approve", "reject", "delete"):
        raise HTTPException(404)
    db = get_db()
    try:
        d = db.get(Demonstration, uuid.UUID(demo_id))
        if d:
            if action == "delete":
                db.delete(d)
            elif action == "reject":
                d.status = "rejected"
            else:
                if lat.strip() and lon.strip():
                    d.lat, d.lon = float(lat.replace(",", ".")), float(lon.replace(",", "."))
                d.status = "approved"
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/widerstand", status_code=303)
