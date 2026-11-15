"""Admin: Freigabe der Presseschau-Videos unter /admin/video.

Schutz (Login, Cloudflare Access, CSRF, kein Zugriff ueber Tor) kommt aus der AdminProtectionMiddleware in
app/main.py, die fuer alle Pfade unter /admin gilt.

Ablauf: Entwurf (Job video_script) -> Text pruefen/bearbeiten -> freigeben -> Rendern im Hintergrund ->
Video ansehen, herunterladen, Beschreibung kopieren. Jede Textaenderung setzt auf Entwurf zurueck.

Ausserdem haengt init() die nicht-oeffentlichen Videoseiten unter /teilen/<schluessel> an (app/video/teilen.py).
"""
import json
import logging
import threading
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models import AppState, DailySummary, VideoDraft
from app.video import render, script, teilen

logger = logging.getLogger(__name__)
router = APIRouter()
router.include_router(teilen.router)       # /teilen/<schluessel> – oeffentlich erreichbar, aber nicht verlinkt
_templates = None

STATUS_LABEL = {"draft": "Entwurf – wartet auf Freigabe", "approved": "freigegeben – Rendern startet",
                "rendering": "wird gerendert …", "rendered": "fertig", "failed": "Rendern fehlgeschlagen",
                "rejected": "verworfen"}


def init(templates: Jinja2Templates) -> APIRouter:
    """Von app/main.py aufgerufen, damit die Seiten dieselbe Template-Umgebung (Globals, base.html) nutzen."""
    global _templates
    _templates = templates
    return router


def _session():
    return _db.SessionLocal()       # zur Laufzeit nachschlagen (Tests ersetzen SessionLocal)


def _day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(404)


def _get(db, day: date) -> VideoDraft:
    draft = db.scalars(select(VideoDraft).where(VideoDraft.day == day)).first()
    if not draft:
        raise HTTPException(404)
    return draft


def _summary(db, draft: VideoDraft):
    if draft.summary_id:
        s = db.get(DailySummary, draft.summary_id)
        if s:
            return s
    return script.latest_summary(db, draft.day)


def _start_render(draft_id) -> None:
    def work():
        db = _session()
        try:
            render.render_draft(db, draft_id)
        except Exception:
            logger.exception("Video: Rendern im Hintergrund abgebrochen")
        finally:
            db.close()
    threading.Thread(target=work, name=f"video-render-{draft_id}", daemon=True).start()


def _reset_video(draft: VideoDraft) -> None:
    if draft.video_file:
        (Path(get_settings().video_output_dir) / draft.video_file).unlink(missing_ok=True)
    draft.video_file = None
    draft.duration_seconds = None
    draft.rendered_at = None


def _apply_edit(db, draft: VideoDraft, title: str, script_text: str, caption: str) -> list:
    """Speichert Aenderungen. Geaenderter Sprechtext oder Titel verwirft ein fertiges Video."""
    title, script_text, caption = title.strip()[:120], script_text.strip(), caption.strip()
    changed = (title != draft.title) or (script_text != draft.script_text)
    draft.title, draft.script_text, draft.caption = title, script_text, caption
    if changed:
        _reset_video(draft)
        if draft.status != "draft":
            draft.status = "draft"
    problems = script.problems_for(draft, _summary(db, draft))
    draft.problems = json.dumps(problems, ensure_ascii=False)
    draft.updated_at = datetime.now(timezone.utc)
    return problems


def _render_page(request: Request, draft: VideoDraft, summary, message: str = "", error: str = ""):
    intro, outro = script.intro_outro(draft.day)
    problems = json.loads(draft.problems or "[]")
    words = len((draft.script_text or "").split())
    return _templates.TemplateResponse(request, "admin_video_edit.html", {
        "d": draft, "summary": summary, "intro": intro, "outro": outro, "problems": problems,
        "words": words, "seconds": round(words / 2.4 + 9), "status_label": STATUS_LABEL,
        "stale": render.is_stale(draft), "message": message, "error": error,
        "limits": (script.MIN_WORDS, script.MAX_WORDS)})


@router.get("/admin/video", response_class=HTMLResponse)
def video_list(request: Request, msg: str = ""):
    db = _session()
    try:
        drafts = list(db.scalars(select(VideoDraft).order_by(VideoDraft.day.desc()).limit(30)))
        latest = script.latest_summary(db)
        has_latest = bool(latest and any(d.day == latest.summary_date for d in drafts))
        avatar = render.avatar_choice(db)
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_video.html", {
        "drafts": drafts, "status_label": STATUS_LABEL, "missing": render.tools_missing(),
        "enabled": get_settings().video_enabled, "latest": latest, "has_latest": has_latest, "msg": msg,
        "avatars": render.AVATARS, "avatar": avatar})


@router.post("/admin/video/avatar")
def video_avatar(avatar: str = Form("")):
    """Sprecherfigur fuer alle kuenftig gerenderten Videos waehlen (fertige Videos behalten ihre Figur)."""
    if avatar not in render.AVATARS:
        raise HTTPException(400)
    db = _session()
    try:
        row = db.get(AppState, render.AVATAR_STATE_KEY)
        if row:
            row.value, row.updated_at = avatar, datetime.now(timezone.utc)
        else:
            db.add(AppState(key=render.AVATAR_STATE_KEY, value=avatar, updated_at=datetime.now(timezone.utc)))
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/video?msg=figur", status_code=303)


@router.get("/admin/video/figur/{name}.png")
def video_avatar_preview(name: str):
    """Vorschaubild einer Sprecherfigur (offener Mund) fuer die Auswahl."""
    if name not in render.AVATARS:
        raise HTTPException(404)
    path = render.frames_dir(name) / "avatar_C_open.png"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png")


@router.post("/admin/video/generate")
def video_generate():
    """Entwurf fuer die neueste Presseschau jetzt erzeugen (sonst macht das der Job video_script)."""
    def work():
        db = _session()
        try:
            res = script.run(db, force=True, dry_run=False)
            logger.info("Video-Entwurf: %s %s", res.get("status"), res.get("hinweis", ""))
        except Exception:
            logger.exception("Video-Entwurf fehlgeschlagen")
        finally:
            db.close()
    threading.Thread(target=work, name="video-script", daemon=True).start()
    return RedirectResponse("/admin/video?msg=erzeugen", status_code=303)


@router.get("/admin/video/{day}", response_class=HTMLResponse)
def video_edit(request: Request, day: str):
    db = _session()
    try:
        draft = _get(db, _day(day))
        return _render_page(request, draft, _summary(db, draft))
    finally:
        db.close()


@router.post("/admin/video/{day}/save")
def video_save(request: Request, day: str, title: str = Form(""), script_text: str = Form(""),
               caption: str = Form("")):
    db = _session()
    try:
        draft = _get(db, _day(day))
        if draft.status == "rendering":
            return _render_page(request, draft, _summary(db, draft), error="Das Video wird gerade gerendert. "
                                "Bitte warten, bis es fertig ist, und dann ändern.")
        _apply_edit(db, draft, title, script_text, caption)
        db.commit()
        return _render_page(request, draft, _summary(db, draft), message="Gespeichert.")
    finally:
        db.close()


@router.post("/admin/video/{day}/approve")
def video_approve(request: Request, day: str, title: str = Form(""), script_text: str = Form(""),
                  caption: str = Form(""), trotzdem: str = Form("")):
    db = _session()
    try:
        draft = _get(db, _day(day))
        if draft.status in ("rendering",):
            return _render_page(request, draft, _summary(db, draft), error="Wird bereits gerendert.")
        problems = _apply_edit(db, draft, title, script_text, caption)
        if draft.status == "rendered":            # Text unveraendert, nur Beschreibung geaendert
            db.commit()
            return _render_page(request, draft, _summary(db, draft), message="Gespeichert. Das Video ist bereits fertig.")
        if not draft.script_text:
            db.commit()
            return _render_page(request, draft, _summary(db, draft), error="Der Sprechtext ist leer.")
        if problems and not trotzdem:
            db.commit()
            return _render_page(request, draft, _summary(db, draft),
                                error="Es gibt Prüfhinweise. Bitte Text anpassen oder ausdrücklich trotzdem freigeben.")
        missing = render.tools_missing()
        draft.status = "approved"
        draft.approved_at = datetime.now(timezone.utc)
        db.commit()
        if missing:
            return _render_page(request, draft, _summary(db, draft),
                                error="Freigegeben, aber Rendern ist nicht möglich. Es fehlt: " + ", ".join(missing))
        _start_render(draft.id)
    finally:
        db.close()
    return RedirectResponse(f"/admin/video/{day}", status_code=303)


@router.post("/admin/video/{day}/rerender")
def video_rerender(day: str):
    db = _session()
    try:
        draft = _get(db, _day(day))
        if draft.status in ("rendered", "failed", "approved") or render.is_stale(draft):
            _reset_video(draft)
            draft.status, draft.error = "approved", None
            draft.approved_at = datetime.now(timezone.utc)
            db.commit()
            _start_render(draft.id)
    finally:
        db.close()
    return RedirectResponse(f"/admin/video/{day}", status_code=303)


@router.post("/admin/video/{day}/reject")
def video_reject(day: str):
    db = _session()
    try:
        draft = _get(db, _day(day))
        if draft.status != "rendering":
            _reset_video(draft)
            draft.status = "rejected"
            draft.updated_at = datetime.now(timezone.utc)
            db.commit()
    finally:
        db.close()
    return RedirectResponse("/admin/video", status_code=303)


@router.get("/admin/video/{day}/file")
def video_file(day: str, download: int = 0):
    db = _session()
    try:
        draft = _get(db, _day(day))
        name = draft.video_file if draft.status == "rendered" else None
    finally:
        db.close()
    if not name:
        raise HTTPException(404)
    path = Path(get_settings().video_output_dir) / Path(name).name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4", filename=path.name if download else None,
                        content_disposition_type="attachment" if download else "inline")
