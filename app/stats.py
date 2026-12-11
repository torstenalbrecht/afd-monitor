"""Eigene, datenschutzfreundliche Reichweitenmessung (kein Cookie, kein Skript, keine IP-Speicherung).

Was gezaehlt wird (nur Tageswerte in der Datenbank):
- Seitenaufrufe je Pfad, getrennt nach Kanal: web | onion | bot
- ungefaehre Besucherzahl je Tag: Hash aus IP + User-Agent + Tagessalz, nur im Arbeitsspeicher,
  nie gespeichert; am naechsten Tag nicht mehr zuordenbar
- Herkunfts-Domain (nie die volle Referrer-URL)

Was NICHT passiert: keine Cookies, kein localStorage, kein Fingerprinting per Skript, keine Speicherung
von IP, User-Agent oder Hashes, keine Zaehlung bei "Do Not Track"/"Global Privacy Control".

Grenzen (bewusst): Neustart der Anwendung setzt die Tages-Hashes zurueck (Besucher koennen dann am selben
Tag doppelt zaehlen); laufen mehrere Worker, sollte STATS_SECRET gesetzt sein, damit sie dasselbe
Tagessalz nutzen. Tor-Besucher werden nur als Aufrufe gezaehlt (ihre IP ist nicht sichtbar).
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from sqlalchemy import delete, func, select

logger = logging.getLogger(__name__)

EXCLUDED_PREFIXES = ("/admin", "/static", "/api", "/healthz", "/feed", "/sitemap", "/robots", "/og/", "/newsletter/")
BOT_RE = re.compile(
    r"bot\b|bot/|crawl|spider|slurp|facebookexternalhit|bingpreview|preview|curl/|wget|python-|httpx|"
    r"headless|lighthouse|monitor|uptime|scrapy|go-http|java/|okhttp|libwww|feedfetcher|mediapartners|"
    # Link-Vorschauen: jeder Fediverse-Server und Bluesky holen die verlinkte Seite einmal ab
    r"mastodon|pleroma|akkoma|misskey|friendica|gotosocial|lemmy|http\.rb|cardyb|bluesky|whatsapp",
    re.IGNORECASE)
SEARCH_ENGINES = frozenset({"google", "bing", "duckduckgo", "ecosia", "startpage", "qwant", "yandex", "brave",
                            "baidu", "yahoo", "metager", "swisscows", "t-online"})
MAX_PATH_LEN = 160
MAX_KEYS_PER_DAY = 600         # Schutz vor unbegrenzt vielen verschiedenen Pfaden
MAX_HASHES = 200_000           # Obergrenze je Menge im Speicher
FLUSH_EVERY = 60               # Sekunden
RETENTION_DAYS = 400


def is_bot(ua: str) -> bool:
    return not ua or bool(BOT_RE.search(ua))


def referrer_domain(ref: str, own_hosts: set) -> str | None:
    """Nur die Domain; eigene Seiten, leere oder unbrauchbare Werte -> None."""
    if not ref:
        return None
    try:
        u = urlparse(ref)
        if u.scheme not in ("http", "https"):
            return None
        host = (u.hostname or "").lower()
    except ValueError:
        return None
    host = host[4:] if host.startswith("www.") else host
    if not host or "." not in host or host.endswith(".onion"):
        return None
    if any(host == h or host.endswith("." + h) for h in own_hosts if h):
        return None
    return host[:100]


def is_search_engine(domain: str) -> bool:
    """Grobe Zuordnung ueber die Domain-Bestandteile ('www.google.de' -> google)."""
    return any(label in SEARCH_ENGINES for label in domain.split("."))


REF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,29}$")
REF_PREFIX = "ref:"


def clean_ref(value: str) -> str | None:
    """Kampagnenkennung aus ?ref=... (z. B. newsletter, mastodon). Nur kurze, harmlose Kennungen."""
    v = (value or "").strip().lower()
    return v if REF_RE.match(v) else None


def clean_path(path: str) -> str:
    p = (path or "/").split("?")[0]
    if len(p) > 1:
        p = p.rstrip("/")
    return p[:MAX_PATH_LEN] or "/"


class Collector:
    def __init__(self, secret: str | None = None):
        self._secret = (secret or os.environ.get("STATS_SECRET") or secrets.token_hex(16)).encode()
        self._lock = threading.Lock()
        self._views: Counter = Counter()                   # (day, path, channel) -> Delta seit letztem Flush
        self._seen: dict = defaultdict(set)                # (day, path, channel) -> Hashes (nur RAM)
        self._refs: Counter = Counter()                    # (day, domain) -> Delta
        self._last_flush = time.time()
        self._last_purge: date | None = None

    # -- Aufzeichnen ---------------------------------------------------------
    def _visitor(self, day: date, ip: str, ua: str) -> str:
        key = hmac.new(self._secret, day.isoformat().encode(), hashlib.sha256).digest()   # Tagessalz
        return hashlib.blake2b(f"{ip}|{ua}".encode(), key=key, digest_size=8).hexdigest()

    def record(self, path: str, channel: str, ip: str = "", ua: str = "", referer: str = "",
               own_hosts: set | None = None, now: datetime | None = None, ref: str = "") -> None:
        day = (now or datetime.now(timezone.utc)).date()
        path = clean_path(path)
        with self._lock:
            known = {k[1] for k in self._views if k[0] == day}
            if path not in known and len(known) >= MAX_KEYS_PER_DAY:
                path = "/(weitere)"
            hashed = channel == "web"                        # nur Web-Besucher; Bots und Tor nur als Aufrufe
            vid = self._visitor(day, ip, ua) if hashed else None
            for p in (path, "*"):
                k = (day, p, channel)
                self._views[k] += 1
                if vid and len(self._seen[k]) < MAX_HASHES:
                    self._seen[k].add(vid)
            if channel == "web":
                dom = referrer_domain(referer, own_hosts or set())
                if dom:
                    self._refs[(day, dom)] += 1
                camp = clean_ref(ref)
                if camp:                               # Kampagne: eigene Zeile "ref:<name>" in referrer_daily
                    known_refs = sum(1 for k in self._refs if k[0] == day and k[1].startswith(REF_PREFIX))
                    if (day, REF_PREFIX + camp) in self._refs or known_refs < 100:
                        self._refs[(day, REF_PREFIX + camp)] += 1

    # -- Schreiben -----------------------------------------------------------
    def due(self) -> bool:
        return time.time() - self._last_flush >= FLUSH_EVERY

    def flush(self, db) -> int:
        """Schreibt die Deltas (Aufrufe addiert, Besucher als Maximum) und verwirft alte Tages-Hashes."""
        from app.models import PageviewDaily, ReferrerDaily
        with self._lock:
            views, refs = self._views, self._refs
            visitors = {k: len(v) for k, v in self._seen.items()}
            self._views, self._refs = Counter(), Counter()
            self._last_flush = time.time()
            today = datetime.now(timezone.utc).date()
            for k in [k for k in self._seen if k[0] < today]:
                del self._seen[k]
        if not views and not refs:
            return 0
        ins = _insert_for(db)
        try:
            for (day, path, ch), n in views.items():
                stmt = ins(PageviewDaily).values(day=day, path=path, channel=ch, views=n,
                                                 visitors=visitors.get((day, path, ch), 0))
                vis_col = PageviewDaily.visitors
                db.execute(stmt.on_conflict_do_update(
                    index_elements=["day", "path", "channel"],
                    set_={"views": PageviewDaily.views + stmt.excluded.views,
                          "visitors": _greatest(db, vis_col, stmt.excluded.visitors)}))
            for (day, dom), n in refs.items():
                stmt = ins(ReferrerDaily).values(day=day, domain=dom, views=n)
                db.execute(stmt.on_conflict_do_update(
                    index_elements=["day", "domain"],
                    set_={"views": ReferrerDaily.views + stmt.excluded.views}))
            if self._last_purge != today:
                cutoff = today - timedelta(days=RETENTION_DAYS)
                db.execute(delete(PageviewDaily).where(PageviewDaily.day < cutoff))
                db.execute(delete(ReferrerDaily).where(ReferrerDaily.day < cutoff))
                self._last_purge = today
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Statistik: Schreiben fehlgeschlagen (Tabellen migriert?)")
            return 0
        return len(views) + len(refs)


def _insert_for(db):
    name = db.get_bind().dialect.name
    if name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert


def _greatest(db, col, new):
    from sqlalchemy import case
    return case((new > col, new), else_=col)


collector = Collector()


# ── Auswertung ───────────────────────────────────────────────────────────────

def report(db, days: int = 30, today: date | None = None) -> dict:
    from app.models import PageviewDaily as P, ReferrerDaily as R
    today = today or datetime.now(timezone.utc).date()
    start = today - timedelta(days=days - 1)
    rows = db.execute(select(P.day, P.channel, P.views, P.visitors).where(P.path == "*")
                      .where(P.day >= start)).all()
    daily = {start + timedelta(days=i): {"views": 0, "visitors": 0, "bots": 0} for i in range(days)}
    split = Counter()
    for day, ch, v, vis in rows:
        d = daily.get(day)
        if d is None:
            continue
        split[ch] += v
        if ch == "bot":
            d["bots"] += v
        else:
            d["views"] += v
            d["visitors"] += vis
    pages = db.execute(select(P.path, func.sum(P.views)).where(P.path != "*").where(P.channel != "bot")
                       .where(P.day >= start).group_by(P.path).order_by(func.sum(P.views).desc()).limit(25)).all()
    refs = db.execute(select(R.domain, func.sum(R.views)).where(R.day >= start).group_by(R.domain)
                      .order_by(func.sum(R.views).desc()).limit(200)).all()
    campaigns = [(d[len(REF_PREFIX):], int(v)) for d, v in refs if d.startswith(REF_PREFIX)]
    refs = [(d, v) for d, v in refs if not d.startswith(REF_PREFIX)]
    search = sum(v for d, v in refs if is_search_engine(d))
    total_views = sum(d["views"] for d in daily.values())
    return {
        "days": days,
        "daily": [{"day": d.isoformat(), **v} for d, v in sorted(daily.items())],
        "total_views": total_views,
        "total_visitors": sum(d["visitors"] for d in daily.values()),
        "pages": [(p, int(v)) for p, v in pages],
        "referrers": [(d, int(v)) for d, v in refs[:20]],
        "search_views": int(search),
        "campaigns": campaigns[:30],
        "referrer_total": int(sum(v for _, v in refs)),
        "split": dict(split),
    }
