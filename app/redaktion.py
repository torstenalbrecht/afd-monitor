"""Redaktion: Presseschau, Berichte und Social-Posts werden nur noch von Hand veroeffentlicht.

- Presseschau (app/pipeline/summarize.py): der Job legt taeglich Entwuerfe an (DailySummary.entwurf = True). Entwuerfe
  sind oeffentlich unsichtbar: ein Filter in app/models.py blendet sie in allen Abfragen aus, ausser mit
  execution_options(entwuerfe=True).
- Tagesbericht, Satire, Wochenbericht: kein Timer mehr, erzeugt per Knopf hier (Hintergrund-Thread, Stand in AppState).
  Einen oeffentlichen Blog gibt es nicht mehr; freigegebene Tages- und Wochenberichte gehen nur per Newsletter raus.
- Social-Posts gibt es gar nicht mehr automatisch; sie werden hier aus einer veroeffentlichten Presseschau gebaut.

Hier wird geprueft, bearbeitet und veroeffentlicht. Einbinden in main.py:
    from app import redaktion as _redaktion  # noqa: E402
    app.include_router(_redaktion.init(templates))
"""
import json
import logging
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

logger = logging.getLogger(__name__)
router = APIRouter()
_templates: Optional[Jinja2Templates] = None
ENTWUERFE = {"entwuerfe": True}
TAGE = 7


def init(templates: Jinja2Templates) -> APIRouter:
    global _templates
    _templates = templates
    return router


def _session():
    from app.db import SessionLocal
    return SessionLocal()


def _md(text: str):
    from app.textclean import safe_markdown
    return safe_markdown(text or "")


def _now():
    return datetime.now(timezone.utc)


def _land(code):
    from app.stats_public import BUNDESLAND_NAME
    return BUNDESLAND_NAME.get(code, code) if code else "Bund"


# ── Übersicht ────────────────────────────────────────────────────────────────

@router.get("/admin/redaktion", response_class=HTMLResponse)
def uebersicht(request: Request, msg: str = ""):
    from app.models import BlogPost, DailySummary
    from app import social_state as social
    db = _session()
    try:
        since = date.today() - timedelta(days=TAGE)
        rows = list(db.scalars(select(DailySummary).where(DailySummary.summary_date >= since)
                               .order_by(DailySummary.summary_date.desc(), DailySummary.bundesland.asc().nulls_first())
                               .execution_options(**ENTWUERFE)))
        tage = {}
        for s in rows:
            tage.setdefault(s.summary_date, []).append(s)
        blog = list(db.scalars(select(BlogPost).where(BlogPost.day >= since - timedelta(days=7))
                               .order_by(BlogPost.day.desc(), BlogPost.created_at.desc()).limit(40)))
        social_tage = []
        for d in sorted({s.summary_date for s in rows if s.bundesland is None and not s.entwurf}, reverse=True):
            social_tage.append((d, social.load_state(db, d)))
        job = _job_laden(db)
        from app import podcast
        folgen = _sicher(db, lambda: podcast.letzte(db), [])
    finally:
        db.close()
    from app.blog import store
    heute = date.today()
    return _templates.TemplateResponse(request, "admin_redaktion.html", {
        "tage": tage, "blog": blog, "social_tage": social_tage, "land": _land, "msg": msg,
        "job": job, "job_laeuft": _laeuft(job), "arten": ARTEN, "labels": store.KIND_LABEL, "folgen": folgen,
        "gestern": heute - timedelta(days=1), "heute": heute, "letzte_woche": heute - timedelta(days=heute.weekday() + 7)})


def _sicher(db, fn, default):
    """Fuer Bereiche, deren Tabelle es vor der Migration noch nicht gibt: Uebersicht bleibt benutzbar.
    Laeuft in einem Savepoint: ein Fehler rollt nur diesen zurueck. Ein db.rollback() auf der ganzen Sitzung
    wuerde die schon geladenen Presseschauen und Berichte verwerfen (Fehler beim Anzeigen -> 500)."""
    try:
        with db.begin_nested():
            return fn()
    except Exception as exc:   # noqa: BLE001
        logger.warning("Redaktion: %s", str(exc).splitlines()[0][:160])
        return default


# ── Erzeugen: Tagesbericht, Satire, Wochenbericht (per Knopf, kein Timer) ───────

ARTEN = {"tagesbericht": "Tagesbericht", "satire": "Satire", "wochenbericht": "Wochenbericht"}
JOB_KEY = "redaktion:erzeugen"
JOB_MAX = timedelta(hours=3)        # laenger "laeuft" = abgebrochen (z. B. Neustart), dann darf neu gestartet werden
_lock = threading.Lock()


def _job_laden(db) -> Optional[dict]:
    from app.models import AppState
    row = db.get(AppState, JOB_KEY)
    try:
        return json.loads(row.value) if row and row.value else None
    except ValueError:
        return None


def _job_speichern(db, job: dict) -> None:
    from app.models import AppState
    row = db.get(AppState, JOB_KEY)
    value = json.dumps(job, ensure_ascii=False, default=str)
    if row:
        row.value, row.updated_at = value, _now()
    else:
        db.add(AppState(key=JOB_KEY, value=value, updated_at=_now()))
    db.commit()


def _laeuft(job: Optional[dict]) -> bool:
    if not job or job.get("status") != "laeuft":
        return False
    try:
        return _now() - datetime.fromisoformat(job["start"]) < JOB_MAX
    except (KeyError, ValueError, TypeError):
        return False


def _slug_aus(ziel: str) -> str:
    marker = "/admin/redaktion/blog/"
    if marker not in (ziel or ""):
        return ""
    return ziel.split(marker, 1)[1].split()[0].split(",")[0]


def _erzeugen(art: str, tag: date, neu: bool) -> None:
    """Laeuft im Hintergrund-Thread (das Modell braucht je nach Batch-Modus Minuten)."""
    from app.blog import daily_blog, weekly
    db = _session()
    try:
        try:
            if art == "wochenbericht":
                res = weekly.run(db, tag, force=neu, publisher="monitor")
            else:
                res = daily_blog.run(db, tag, force=neu, satire=(art == "satire"), publisher="monitor")
        except Exception as exc:          # noqa: BLE001 -- Fehler gehoert in die Anzeige, nicht ins Nichts
            logger.exception("Redaktion: Erzeugen %s %s fehlgeschlagen", art, tag)
            db.rollback()
            res = {"status": "fehler", "hinweis": f"{type(exc).__name__}: {str(exc)[:300]}"}
        job = _job_laden(db) or {}
        job.update(status="fertig" if res.get("status") in ("draft", "published") else res.get("status", "fehler"),
                   ende=_now().isoformat(), hinweis=res.get("hinweis", ""), titel=res.get("titel", ""),
                   probleme=list(res.get("probleme") or [])[:20], fehler=list(res.get("fehler") or [])[:5],
                   slug=_slug_aus(res.get("ziel", "")))
        _job_speichern(db, job)
    finally:
        db.close()


def _starten(art: str, tag: date, neu: bool) -> None:
    threading.Thread(target=_erzeugen, args=(art, tag, neu), name=f"redaktion-{art}", daemon=True).start()


@router.post("/admin/redaktion/erzeugen")
def erzeugen(art: str = Form(...), datum: str = Form(default=""), neu: str = Form(default="")):
    if art not in ARTEN:
        raise HTTPException(400)
    from app.blog.weekly import last_week
    try:
        tag = date.fromisoformat(datum) if datum else (last_week() if art == "wochenbericht"
                                                       else date.today() - timedelta(days=1))
    except ValueError:
        return RedirectResponse("/admin/redaktion?msg=datum#erzeugen", status_code=303)
    if art == "wochenbericht":
        tag -= timedelta(days=tag.weekday())          # immer der Montag der Woche
    zukunft = tag > date.today() if art == "wochenbericht" else tag >= date.today()   # Tagesbericht: nur abgeschlossene Tage
    if zukunft:
        return RedirectResponse("/admin/redaktion?msg=datum#erzeugen", status_code=303)
    with _lock:
        db = _session()
        try:
            if _laeuft(_job_laden(db)):
                return RedirectResponse("/admin/redaktion?msg=laeuft#erzeugen", status_code=303)
            _job_speichern(db, {"art": art, "tag": tag.isoformat(), "neu": bool(neu), "status": "laeuft",
                                "start": _now().isoformat()})
        finally:
            db.close()
    _starten(art, tag, bool(neu))
    return RedirectResponse("/admin/redaktion?msg=gestartet#erzeugen", status_code=303)


# ── Presseschau ──────────────────────────────────────────────────────────────

def _summary(db, sid: str):
    from app.models import DailySummary
    try:
        key = uuid.UUID(sid)
    except ValueError:
        raise HTTPException(404)
    s = db.get(DailySummary, key, execution_options=ENTWUERFE)
    if not s:
        raise HTTPException(404)
    return s


@router.get("/admin/redaktion/presseschau/{sid}", response_class=HTMLResponse)
def presseschau(request: Request, sid: str, msg: str = ""):
    from app.models import Post, SummaryItem
    db = _session()
    try:
        s = _summary(db, sid)
        posts = list(db.scalars(select(Post).join(SummaryItem, SummaryItem.post_id == Post.id)
                                .where(SummaryItem.summary_id == s.id).order_by(Post.published_at.asc()).limit(400)))
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_redaktion_presseschau.html", {
        "s": s, "html": _md(s.summary_text), "posts": posts, "land": _land(s.bundesland), "msg": msg})


@router.post("/admin/redaktion/presseschau/{sid}")
def presseschau_speichern(sid: str, aktion: str = Form(...), text: str = Form(default="")):
    if aktion not in ("speichern", "veroeffentlichen", "zurueckziehen"):
        raise HTTPException(400)
    db = _session()
    try:
        s = _summary(db, sid)
        neu = text.replace("\r\n", "\n").strip()
        if aktion != "zurueckziehen":
            if not neu:
                return RedirectResponse(f"/admin/redaktion/presseschau/{sid}?msg=leer", status_code=303)
            if neu != (s.summary_text or "").strip():
                s.summary_text, s.bearbeitet_am = neu, _now()
        if aktion == "veroeffentlichen":
            if s.entwurf or not s.veroeffentlicht_am:
                s.veroeffentlicht_am = _now()
            s.entwurf, s.ki_hinweis = False, False
        elif aktion == "zurueckziehen":
            s.entwurf = True
        db.commit()
    finally:
        db.close()
    return RedirectResponse(f"/admin/redaktion/presseschau/{sid}?msg={aktion}", status_code=303)


@router.post("/admin/redaktion/presseschau-tag/{tag}")
def presseschau_tag(tag: str):
    """Alle Länder-Entwürfe eines Tages auf einmal veröffentlichen, ohne Einzelprüfung -- deshalb mit KI-Hinweis.
    Die bundesweite Presseschau wird immer einzeln geprüft."""
    from app.models import DailySummary
    try:
        day = date.fromisoformat(tag)
    except ValueError:
        raise HTTPException(404)
    db = _session()
    try:
        rows = list(db.scalars(select(DailySummary).where(DailySummary.summary_date == day,
                                                          DailySummary.bundesland.is_not(None),
                                                          DailySummary.entwurf.is_(True))
                               .execution_options(**ENTWUERFE)))
        for s in rows:   # ohne Einzelpruefung: oeffentlich mit KI-Hinweis
            s.entwurf, s.ki_hinweis, s.veroeffentlicht_am = False, True, _now()
        db.commit()
    finally:
        db.close()
    return RedirectResponse(f"/admin/redaktion?msg=laender-{len(rows)}", status_code=303)


# ── Blog ─────────────────────────────────────────────────────────────────────

def _blog(db, slug: str):
    from app.blog import store
    p = store.by_slug(db, slug, include_drafts=True)
    if not p:
        raise HTTPException(404)
    return p


@router.get("/admin/redaktion/blog/{slug}", response_class=HTMLResponse)
def blog(request: Request, slug: str, msg: str = ""):
    from app.blog import store
    db = _session()
    try:
        p = _blog(db, slug)
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_redaktion_blog.html", {
        "p": p, "html": _md(p.body_md), "labels": store.KIND_LABEL, "msg": msg})


@router.post("/admin/redaktion/blog/{slug}")
def blog_speichern(slug: str, aktion: str = Form(...), title: str = Form(default=""),
                   excerpt: str = Form(default=""), body: str = Form(default="")):
    if aktion not in ("speichern", "veroeffentlichen", "zurueckziehen"):
        raise HTTPException(400)
    db = _session()
    try:
        p = _blog(db, slug)
        if aktion != "zurueckziehen":
            title, body = " ".join(title.split())[:300], body.replace("\r\n", "\n").strip()
            if not title or not body:
                return RedirectResponse(f"/admin/redaktion/blog/{slug}?msg=leer", status_code=303)
            p.title, p.excerpt, p.body_md = title, " ".join(excerpt.split()), body
        if aktion == "veroeffentlichen":
            if p.status != "published":
                p.published_at = _now()
            p.status = "published"
        elif aktion == "zurueckziehen":
            p.status = "draft"
        p.updated_at = _now()
        db.commit()
    finally:
        db.close()
    return RedirectResponse(f"/admin/redaktion/blog/{slug}?msg={aktion}", status_code=303)


# ── Social ───────────────────────────────────────────────────────────────────

def _bund_veroeffentlicht(db, limit: int = 14):
    from app.models import DailySummary
    return list(db.scalars(select(DailySummary).where(DailySummary.bundesland.is_(None))   # nur veroeffentlichte
                           .order_by(DailySummary.summary_date.desc()).limit(limit)))


@router.get("/admin/redaktion/social", response_class=HTMLResponse)
def social_seite(request: Request, datum: str = ""):
    from app import social_post as sp, social_state as social
    from app.config import get_settings
    db = _session()
    try:
        auswahl = _bund_veroeffentlicht(db)
        s = next((x for x in auswahl if x.summary_date.isoformat() == datum), auswahl[0] if auswahl else None)
        tag, texte, alt, state = None, {}, "", {}
        if s:
            tag = s.summary_date
            texte = {p: sp.build_text(s, lim) for p, lim in sp.LIMITS.items()}
            state = social.load_state(db, tag)
            try:
                from app import social_card
                from app.stats_public import public_stats
                alt = social_card.alt_text(social_card.card_data(public_stats(db, days=31)))
            except Exception:
                alt = ""
        tage = [x.summary_date for x in auswahl]
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_redaktion_social.html", {
        "tag": tag, "tage": tage, "texte": texte, "alt": alt, "state": state, "limits": sp.LIMITS,
        "eingerichtet": social.configured(get_settings()), "ergebnis": None})


@router.get("/admin/redaktion/social/karte.png")
def social_karte():
    from app import social_card
    from app.stats_public import public_stats
    db = _session()
    try:
        c = social_card.card_data(public_stats(db, days=31))
    finally:
        db.close()
    if not c["bars"]:
        raise HTTPException(404)
    return Response(social_card.render(c), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/admin/redaktion/social", response_class=HTMLResponse)
async def social_posten(request: Request):
    from app import social_post as sp, social_state as social
    from app.config import get_settings
    form = await request.form()
    settings = get_settings()
    on = social.configured(settings)
    db = _session()
    try:
        auswahl = _bund_veroeffentlicht(db)
        tage = [x.summary_date for x in auswahl]
        tag = next((d for d in tage if d.isoformat() == form.get("datum", "")), None)
        if not tag:
            raise HTTPException(400, "Nur zu einer veröffentlichten Presseschau kann gepostet werden.")
        texte = {p: (form.get(f"text_{p}") or "").replace("\r\n", "\n") for p in sp.LIMITS}
        wahl = {p: texte[p] for p in form.getlist("plattform") if p in sp.LIMITS and on.get(p) and texte[p].strip()}
        alt = (form.get("alt") or "").strip()
        bild = sp.make_card(db)[0] if (wahl and form.get("bild")) else None
        ergebnis = sp.post(db, tag, wahl, bild, alt, settings) if wahl else {}
        state = social.load_state(db, tag)
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_redaktion_social.html", {
        "tag": tag, "tage": tage, "texte": texte, "alt": alt, "state": state, "limits": sp.LIMITS,
        "eingerichtet": on, "ergebnis": ergebnis or {"": (False, "Keine Plattform ausgewählt.")}})
