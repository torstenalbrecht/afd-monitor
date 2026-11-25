"""Fraktionen der AfD: Bundestag und Landtage, gebildet aus den Personen (/persons, Feld "Ebene").

    /fraktionen               Übersicht: je Parlament Zahl der Abgeordneten, Vorsitz, Telegram-Beiträge (30 Tage)
    /fraktionen/<slug>        Mitglieder mit Rolle und Kanälen, z. B. /fraktionen/landtag-sachsen

Die offiziellen Kanäle der Fraktionen selbst (Webseite, Telegram, X …) stehen in app_state
"fraktion_kanaele" und werden mit scripts/fraktionskanaele.py gepflegt.

Die Daten kommen aus der Personen-Tabelle (gefüllt mit scripts/personen_import.py). Es gibt keine
eigene Tabelle und keine Migration. Wer die Fraktion verlässt, fällt mit dem nächsten Import
(--deaktivieren) automatisch heraus.
"""
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

router = APIRouter()
_templates = None
EBENEN = ("Bundestag", "Landtag", "Abgeordnetenhaus", "Bürgerschaft")
LEAD = ("fraktionsvorsitz", "vorsitzende", "vorsitzender")
ROLE_RANK = ["Fraktionsvorsitzende", "Fraktionsvorsitzender", "Ehrenvorsitzender", "Stellv. Fraktionsvorsitzende",
             "Stellv. Fraktionsvorsitzender", "Erster Parlamentarischer Geschäftsführer",
             "Parlamentarische Geschäftsführerin", "Parlamentarischer Geschäftsführer"]


def init(templates) -> APIRouter:
    global _templates
    _templates = templates
    return router


# ── reine Funktionen (getestet) ─────────────────────────────────────────────

def slugify(s: str) -> str:
    s = (s or "").lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def is_parliament(level: str) -> bool:
    return (level or "").startswith(EBENEN)


def role_rank(role: str) -> int:
    r = (role or "").strip()
    return ROLE_RANK.index(r) if r in ROLE_RANK else (len(ROLE_RANK) if r and r != "Abgeordnete/r" else 99)


def is_lead(role: str) -> bool:
    r = (role or "").lower()
    return any(k in r for k in LEAD) and "stellv" not in r and "ehren" not in r


def group(persons: list) -> list:
    """Personen -> Fraktionen [{name, slug, bundesland, mitglieder, vorsitz, ...}], Bundestag zuerst, dann nach Größe."""
    out = {}
    for p in persons:
        lvl = getattr(p, "party_level", None) or ""
        if not getattr(p, "active", True) or not is_parliament(lvl):
            continue
        f = out.setdefault(lvl, {"name": lvl, "slug": slugify(lvl), "bundesland": "", "mitglieder": []})
        f["mitglieder"].append(p)
        if lvl != "Bundestag" and not f["bundesland"] and getattr(p, "bundesland", None):
            f["bundesland"] = p.bundesland
    for f in out.values():
        f["mitglieder"].sort(key=lambda p: (role_rank(p.role), (p.name or "").split()[-1].lower()))
        f["vorsitz"] = [p for p in f["mitglieder"] if is_lead(p.role)]
        f["n"] = len(f["mitglieder"])
        f["n_telegram"] = sum(1 for p in f["mitglieder"] if p.telegram_handle)
        f["n_x"] = sum(1 for p in f["mitglieder"] if p.twitter_handle)
        f["n_tiktok"] = sum(1 for p in f["mitglieder"] if p.tiktok_handle)
    return sorted(out.values(), key=lambda f: (f["name"] != "Bundestag", -f["n"], f["name"]))


PLATTFORM_NAME = {"webseite": "Webseite", "telegram": "Telegram", "x": "X", "tiktok": "TikTok",
                  "youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
BEOBACHTBAR = ("telegram", "x", "tiktok")


def _handle(plattform: str, url: str) -> str:
    from urllib.parse import urlparse
    return urlparse(url or "").path.strip("/").lstrip("@").split("/")[-1].lower()


def attach_channels(fraktionen: list, state: dict, monitored: set) -> list:
    """Kanäle der Fraktion anhängen: f["kanaele"] = [{plattform, name, url, handle, beobachtet}].
    monitored: {(kind, handle_lower)} aus monitored_channels; X zählt über RSS-Feeds ("x", name)."""
    for f in fraktionen:
        f["kanaele"] = []
        for plattform, urls in (state.get(f["name"]) or {}).items():
            for url in urls:
                h = _handle(plattform, url)
                f["kanaele"].append({"plattform": plattform, "name": PLATTFORM_NAME.get(plattform, plattform),
                                     "url": url, "handle": h,
                                     "beobachtet": plattform in BEOBACHTBAR and (plattform, h) in monitored})
        f["kanaele"].sort(key=lambda k: list(PLATTFORM_NAME).index(k["plattform"]) if k["plattform"] in PLATTFORM_NAME else 99)
        f["n_eigene"] = sum(1 for k in f["kanaele"] if k["plattform"] != "webseite")
        f["n_ungesehen"] = sum(1 for k in f["kanaele"] if k["plattform"] in BEOBACHTBAR and not k["beobachtet"])
    return fraktionen


def feed_user(handle: str) -> str:
    """Nutzername aus einem RSS-Bridge-/Nitter-Feed für X, sonst ''."""
    m = re.search(r"(?:[?&]u=|nitter[^/]*/|twitter\.com/|x\.com/)@?([A-Za-z0-9_]{1,15})(?:/rss|[&/]|$)", handle or "", re.I)
    return m.group(1).lower() if m else ""


# ── Daten ───────────────────────────────────────────────────────────────────

def _load():
    import app.db as _db
    from sqlalchemy import func, select
    from app.models import Person, Post
    since = datetime.now(timezone.utc) - timedelta(days=30)
    with _db.SessionLocal() as db:
        persons = list(db.scalars(select(Person).where(Person.active.is_(True))))
        handles = {p.telegram_handle.lower().lstrip("@") for p in persons if p.telegram_handle}
        posts = {}
        if handles:
            for ch, n in db.execute(select(Post.channel_or_account, func.count(Post.id))
                                    .where(Post.source == "telegram", Post.published_at >= since,
                                           func.lower(Post.channel_or_account).in_(handles))
                                    .group_by(Post.channel_or_account)):
                posts[(ch or "").lower().lstrip("@")] = n
        state, monitored = {}, set()
        try:
            from app.models import AppState, MonitoredChannel
            row = db.get(AppState, "fraktion_kanaele")
            if row and row.value:
                import json
                state = (json.loads(row.value) if isinstance(row.value, str) else row.value).get("fraktionen", {})
            for kind, h in db.execute(select(MonitoredChannel.kind, MonitoredChannel.handle)
                                      .where(MonitoredChannel.active.is_(True))):
                if kind == "rss":
                    u = feed_user(h)
                    if u:
                        monitored.add(("x", u))
                else:
                    monitored.add((kind, (h or "").lower().lstrip("@")))
        except Exception:  # Kanäle sind Zusatz: Seite soll ohne sie funktionieren
            db.rollback()
        db.expunge_all()
    return persons, posts, state, monitored


def _with_posts(fraktionen: list, posts: dict) -> list:
    for f in fraktionen:
        f["posts_30t"] = 0
        for p in f["mitglieder"]:
            n = posts.get((p.telegram_handle or "").lower().lstrip("@"), 0)
            p.posts_30t = n
            f["posts_30t"] += n
    return fraktionen


@router.get("/fraktionen", response_class=HTMLResponse)
def fraktionen_page(request: Request):
    persons, posts, state, monitored = _load()
    fr = attach_channels(_with_posts(group(persons), posts), state, monitored)
    return _templates.TemplateResponse(request, "fraktionen.html", {
        "fraktionen": fr, "gesamt": sum(f["n"] for f in fr)})


@router.get("/fraktionen/{slug}", response_class=HTMLResponse)
def fraktion_page(request: Request, slug: str):
    persons, posts, state, monitored = _load()
    fr = attach_channels(_with_posts(group(persons), posts), state, monitored)
    f = next((x for x in fr if x["slug"] == slug), None)
    if not f:
        raise HTTPException(404)
    return _templates.TemplateResponse(request, "fraktion.html", {"f": f, "alle": fr})
