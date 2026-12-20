"""Redaktion: Presseschau, Blog-Tagesbericht und Social-Posts werden nur noch von Hand veroeffentlicht.

Die Jobs legen taeglich Entwuerfe an:
- Presseschau (app/pipeline/summarize.py) mit DailySummary.entwurf = True. Entwuerfe sind oeffentlich unsichtbar:
  ein Filter in app/models.py blendet sie in allen Abfragen aus, ausser mit execution_options(entwuerfe=True).
- Blog-Tagesbericht (app/blog/daily_blog.py) immer mit status = "draft".
- Social-Posts gibt es gar nicht mehr automatisch; sie werden hier aus einer veroeffentlichten Presseschau gebaut.

Hier wird geprueft, bearbeitet und veroeffentlicht. Einbinden in main.py:
    from app import redaktion as _redaktion  # noqa: E402
    app.include_router(_redaktion.init(templates))
"""
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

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
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_redaktion.html", {
        "tage": tage, "blog": blog, "social_tage": social_tage, "land": _land, "msg": msg})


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
