import math
import os
import shutil
import struct
import wave
from datetime import date, datetime, timezone
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest
from fastapi.testclient import TestClient

SUMMARY = ("Die AfD hat am Wochenende in Thüringen 1.500 Beiträge veröffentlicht. Schwerpunkt war die Migrationspolitik. "
           "Der Landesverband kündigte eine Kampagne zur Kommunalwahl an. Laut Verfassungsschutz gilt der Landesverband "
           "als gesichert rechtsextrem. Auf Telegram verbreiteten 12 Kanäle denselben Text.")

GOOD = ("Die AfD hat am Wochenende in Thüringen 1500 Beiträge veröffentlicht. Im Mittelpunkt stand die Migrationspolitik. "
        "Der Landesverband kündigte außerdem eine Kampagne zur Kommunalwahl an. Der Verfassungsschutz stuft diesen "
        "Landesverband als gesichert rechtsextrem ein. Auffällig war ein Muster auf Telegram. Zwölf Kanäle verbreiteten "
        "dort denselben Text, teils im Abstand weniger Minuten. Solche Muster deuten auf abgestimmte Verbreitung hin. "
        "Ob es eine zentrale Steuerung gibt, lässt sich aus den Daten allein nicht sagen. Der Monitor beobachtet die "
        "Kanäle weiter und dokumentiert, welche Inhalte wann und wo erscheinen. Wie sich die angekündigte Kampagne "
        "entwickelt, zeigen die nächsten Wochen. Wer die einzelnen Beiträge nachlesen möchte, findet sie in der "
        "Presseschau mit Links zu allen Quellen. Dort steht auch, wie viele Beiträge im Wortlaut ausgewertet wurden "
        "und welche nur über Zahlen in den Überblick eingeflossen sind.")


@pytest.fixture()
def env(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import main, models  # noqa: F401
    from app.db import Base
    from app.config import get_settings
    import app.db
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    monkeypatch.setattr(app.db, "SessionLocal", S)
    monkeypatch.setattr(main, "ADMIN_SECRET", "")
    s = get_settings()
    monkeypatch.setattr(s, "video_output_dir", str(tmp_path / "videos"))
    monkeypatch.setattr(s, "video_enabled", True)
    return TestClient(main.app), S


def _summary(S, day=date(2026, 11, 9)):
    from app.models import DailySummary
    with S() as db:
        row = DailySummary(summary_date=day, bundesland=None, post_count=300, total_count=1500, summary_text=SUMMARY)
        db.add(row)
        db.commit()
        return row.id


def _fake_synth(text, out: Path):
    """Ton statt Stimme: Laenge ~ Textlaenge, damit Zeiten und Untertitel realistisch sind."""
    rate, dur = 22050, 0.05 * len(text) + 0.3
    frames = b"".join(struct.pack("<h", int(3000 * math.sin(2 * math.pi * 180 * i / rate))) for i in range(int(rate * dur)))
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(frames)


def _fake_lipsync(wav):
    with wave.open(str(wav), "rb") as wf:
        dur = wf.getnframes() / wf.getframerate()
    cues, t, shapes = [], 0.0, "BCDEFGHAX"
    while t < dur:
        cues.append({"start": round(t, 2), "end": round(min(dur, t + 0.12), 2), "value": shapes[len(cues) % 9]})
        t += 0.12
    return cues


# ── Pruefregeln ─────────────────────────────────────────────────────────────────────────

def test_validate_accepts_good_text():
    from app.video.script import validate
    assert validate("Kampagne in Thüringen", GOOD, SUMMARY) == []


def test_validate_flags_invented_numbers_quotes_and_own_judgement():
    from app.video.script import validate
    bad = GOOD.replace("1500", "2300") + " Ein Sprecher sagte „wir holen uns das Land zurück“. Das ist faschistisch."
    probs = " | ".join(validate("x" * 70, bad, SUMMARY))
    assert "Zahl 2300" in probs and "Anführungszeichen" in probs and "faschistisch" in probs
    assert "Kurztitel länger" in probs
    assert "Länge" in " ".join(validate("Titel", "Zu kurz.", SUMMARY))
    assert "Markdown" in " ".join(validate("Titel", GOOD + " Mehr unter https://example.org", SUMMARY))


def test_parse_answer():
    from app.video.script import parse_answer
    out = parse_answer("```\nKURZTITEL: Kampagne in Thüringen\n---SPRECHTEXT---\nErster Satz.\n\n\n\nZweiter  Satz.\n```")
    assert out == {"title": "Kampagne in Thüringen", "script_text": "Erster Satz.\n\nZweiter Satz."}
    assert parse_answer("Hier ist der Text: bla") is None


# ── Entwurf erzeugen ─────────────────────────────────────────────────────────────────────

def test_run_creates_draft_once(env, monkeypatch):
    c, S = env
    _summary(S, date.today())
    from app.video import script
    from app.models import VideoDraft
    calls = []
    monkeypatch.setattr(script, "submit_and_wait", lambda req: calls.append(req) or
                        {"video": f"KURZTITEL: Kampagne in Thüringen\n---SPRECHTEXT---\n{GOOD}"})
    with S() as db:
        assert script.run(db, dry_run=True)["status"] == "draft"
        assert db.query(VideoDraft).count() == 0                     # dry-run speichert nichts
        res = script.run(db)
        assert res["status"] == "draft" and res["probleme"] == []
        d = db.query(VideoDraft).one()
        assert d.status == "draft" and "EU AI Act" in d.caption and "/summaries/" in d.caption
        assert script.run(db)["status"] == "uebersprungen"            # nur ein Entwurf je Tag
    assert "PRESSESCHAU" in calls[0][0]["messages"][0]["content"] and SUMMARY in calls[0][0]["messages"][0]["content"]


def test_run_respects_switch_and_age(env, monkeypatch):
    c, S = env
    from app.config import get_settings
    from app.video import script
    _summary(S, date(2020, 1, 1))
    with S() as db:
        assert script.run(db)["status"] == "uebersprungen"             # zu alt
        monkeypatch.setattr(get_settings(), "video_enabled", False)
        assert script.run(db)["status"] == "aus"


# ── Freigabe ───────────────────────────────────────────────────────────────────────────

def _draft(S, text=GOOD, status="draft"):
    from app.models import VideoDraft
    sid = _summary(S)
    with S() as db:
        db.add(VideoDraft(day=date(2026, 11, 9), summary_id=sid, title="Kampagne in Thüringen", script_text=text,
                          caption="Beschreibung", status=status, problems="[]"))
        db.commit()


def test_admin_pages_and_approval_requires_ack_of_problems(env, monkeypatch):
    c, S = env
    from app.video import admin
    from app.models import VideoDraft
    started = []
    monkeypatch.setattr(admin, "_start_render", lambda i: started.append(i))
    monkeypatch.setattr(admin.render, "tools_missing", lambda: [])
    _draft(S)
    assert "09.11.2026" in c.get("/admin/video").text
    page = c.get("/admin/video/2026-11-09").text
    assert "Freigeben und rendern" in page and "KI-Sprecherfigur" in page       # fester Abspann sichtbar
    assert c.get("/admin/video/kaputt").status_code == 404

    bad = GOOD.replace("1500", "9999")
    r = c.post("/admin/video/2026-11-09/approve", data={"title": "T", "script_text": bad, "caption": "c"})
    assert "Prüfhinweise" in r.text and "Zahl 9999" in r.text and not started
    with S() as db:
        assert db.query(VideoDraft).one().status == "draft"

    r = c.post("/admin/video/2026-11-09/approve", data={"title": "T", "script_text": bad, "caption": "c", "trotzdem": "1"},
               follow_redirects=False)
    assert r.status_code == 303 and len(started) == 1
    with S() as db:
        d = db.query(VideoDraft).one()
        assert d.status == "approved" and d.approved_at and d.script_text == bad


def test_render_flow_and_edit_resets(env, monkeypatch):
    from app.video.render import frames_dir
    if not shutil.which("ffmpeg") or not (frames_dir("lupe") / "avatar_X_open.png").is_file():
        pytest.skip("ffmpeg oder Figur-Bilder fehlen (werden im Docker-Image gebaut)")
    c, S = env
    from app.video import admin, render
    from app.models import VideoDraft
    monkeypatch.setattr(admin.render, "tools_missing", lambda: [])
    monkeypatch.setattr(admin, "_start_render", lambda i: render.render_draft(
        admin._session(), i, synth=_fake_synth, lipsync_fn=_fake_lipsync))
    _draft(S, text=" ".join(GOOD.split()[:120]) + ".")
    with S() as db:
        db.query(VideoDraft).one().problems = "[]"
        db.commit()
    c.post("/admin/video/2026-11-09/approve", data={"title": "Kampagne in Thüringen",
           "script_text": " ".join(GOOD.split()[:120]) + ".", "caption": "c", "trotzdem": "1"})
    with S() as db:
        d = db.query(VideoDraft).one()
        assert d.status == "rendered", d.error
        assert d.duration_seconds > 20 and d.video_file == "presseschau-2026-11-09.mp4"
    f = c.get("/admin/video/2026-11-09/file")
    assert f.status_code == 200 and f.headers["content-type"] == "video/mp4" and f.content[4:8] == b"ftyp"
    assert "attachment" in c.get("/admin/video/2026-11-09/file?download=1").headers["content-disposition"]
    assert "<video" in c.get("/admin/video/2026-11-09").text

    # nur die Beschreibung aendern: Video bleibt
    c.post("/admin/video/2026-11-09/save", data={"title": "Kampagne in Thüringen",
           "script_text": " ".join(GOOD.split()[:120]) + ".", "caption": "neu"})
    with S() as db:
        assert db.query(VideoDraft).one().status == "rendered"
    # Sprechtext aendern: Video wird verworfen, neue Freigabe noetig
    c.post("/admin/video/2026-11-09/save", data={"title": "Kampagne in Thüringen", "script_text": GOOD, "caption": "neu"})
    with S() as db:
        d = db.query(VideoDraft).one()
        assert d.status == "draft" and d.video_file is None
    assert c.get("/admin/video/2026-11-09/file").status_code == 404
    from app.config import get_settings
    assert not list(Path(get_settings().video_output_dir).glob("*.mp4"))


def test_claim_prevents_double_render_and_failure_is_visible(env):
    c, S = env
    from app.video import render
    from app.models import VideoDraft
    _draft(S, status="approved")
    with S() as db:
        d = db.query(VideoDraft).one()
        assert render.claim(db, d.id) is True
        assert render.claim(db, d.id) is False                      # zweiter Versuch greift nicht
        d.status = "approved"
        db.commit()

        def boom(text, out):
            raise RuntimeError("Stimme fehlt")
        render.render_draft(db, d.id, synth=boom, lipsync_fn=_fake_lipsync)
        db.refresh(d)
        assert d.status == "failed" and "Stimme fehlt" in d.error
    assert "Stimme fehlt" in c.get("/admin/video/2026-11-09").text


def test_stale_rendering_detected():
    from app.video.render import is_stale
    from app.models import VideoDraft
    d = VideoDraft(day=date(2026, 11, 9), script_text="x", status="rendering",
                   approved_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert is_stale(d)
    d.approved_at = datetime.now(timezone.utc)
    assert not is_stale(d)


def test_admin_video_requires_login(env, monkeypatch):
    c, _ = env
    from app import main
    monkeypatch.setattr(main, "ADMIN_SECRET", "geheim")
    assert c.get("/admin/video").status_code == 401
    assert c.post("/admin/video/2026-11-09/approve").status_code == 401
    assert c.get("/admin/video/2026-11-09/file").status_code == 401


def test_avatar_frames_complete():
    from app.video.render import AVATARS, FRAMES, frames_dir
    if not shutil.which("rsvg-convert") and not FRAMES.is_dir():
        pytest.skip("Figur-Bilder werden im Docker-Image gebaut")
    for name in AVATARS:
        for m in "ABCDEFGHX":
            for e in ("open", "closed"):
                assert (frames_dir(name) / f"avatar_{m}_{e}.png").is_file(), (name, m, e)


def test_avatar_choice_and_admin_switch(env, monkeypatch):
    c, S = env
    from app.config import get_settings
    from app.video import admin, render
    monkeypatch.setattr(admin.render, "tools_missing", lambda: [])
    with S() as db:
        assert render.avatar_choice(db) == "lupe"                       # Vorgabe
    monkeypatch.setattr(get_settings(), "video_avatar", "person")
    with S() as db:
        assert render.avatar_choice(db) == "person"                     # VIDEO_AVATAR
    page = c.get("/admin/video").text
    assert "Sprecherfigur" in page and 'value="lupe"' in page and 'value="person" checked' in page
    assert c.post("/admin/video/avatar", data={"avatar": "lupe"}, follow_redirects=False).status_code == 303
    with S() as db:
        assert render.avatar_choice(db) == "lupe"                       # Auswahl hat Vorrang
    assert c.post("/admin/video/avatar", data={"avatar": "../etc"}).status_code == 400
    assert c.get("/admin/video/figur/unbekannt.png").status_code == 404
    assert render.frames_dir("../etc") == render.FRAMES / "lupe"      # kein Pfad ausserhalb der Figuren


def test_render_uses_chosen_avatar(env, monkeypatch, tmp_path):
    from app.video import render
    seen = {}

    def fake_compose(out, workdir, day, wav, duration, cues, segs, frames=None):
        seen["frames"] = frames
        out.write_bytes(b"x")
    monkeypatch.setattr(render, "compose", fake_compose)
    render.render_video(date(2026, 11, 9), GOOD, tmp_path / "v.mp4", synth=_fake_synth, lipsync_fn=_fake_lipsync,
                        avatar="person")
    assert seen["frames"] == render.FRAMES / "person"
