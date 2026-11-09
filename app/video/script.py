"""Sprechtext fuer das Presseschau-Video (KI-Sprecherfigur auf Instagram/X).

Ablauf (wie beim Blog-Agenten jeder Schritt einzeln pruefbar):
1. Quelle    -- die neueste bundesweite Presseschau aus der Datenbank. Sie ist die einzige Wissensquelle des Modells.
2. generate  -- das Modell schreibt KURZTITEL und SPRECHTEXT (zum Vorlesen, ohne Begruessung und Abspann).
3. validate  -- Code prueft: Laenge, Zahlen nur aus der Presseschau, keine Zitate/Links/Markdown,
                keine Einstufungen in eigener Stimme.
4. speichern -- immer als Entwurf (VideoDraft.status = draft). Freigabe und Rendern unter /admin/video.

Begruessung, Abspann und KI-Hinweis haengt der Code an (intro_outro), nie das Modell. Sie sind nicht editierbar.

Aufruf:
    python -m app.video.script [--date YYYY-MM-DD] [--dry-run] [--force]
"""
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.blog.daily_blog import FORBIDDEN
from app.config import get_settings
from app.llm_batch import submit_and_wait
from app.models import DailySummary, VideoDraft

logger = logging.getLogger(__name__)

MIN_WORDS, MAX_WORDS = 110, 200          # ca. 45-80 s Sprechzeit, dazu Begruessung/Abspann
MAX_SENTENCE_WORDS = 28
MAX_TITLE = 60
MAX_AGE_DAYS = 2                          # aeltere Presseschauen werden nicht mehr vertont

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]
WOCHENTAGE = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]

SYSTEM = """\
Du schreibst den Sprechtext fuer ein kurzes Video zur taeglichen Presseschau des AfD-Monitors.
Eine gezeichnete KI-Sprecherfigur liest den Text vor. Du bekommst die PRESSESCHAU des Tages.
Sie ist deine einzige Wissensquelle.

Harte Regeln:
- Nur Tatsachen, Zahlen und Namen aus der Presseschau. Erfinde nichts, runde nicht, rechne nichts aus.
- Keine woertlichen Zitate und keine Anfuehrungszeichen. Aussagen gibst du in indirekter Rede wieder
  und nennst, wer sie gemacht hat.
- Einstufungen wie "rechtsextrem" oder "verfassungsfeindlich" nur, wenn die Presseschau sie einer Quelle
  zuschreibt, und dann mit dieser Quelle. Keine eigenen Wertungen, kein Alarmismus.
- Keine Privatpersonen, keine Nutzernamen, keine Links, keine Hashtags, kein Markdown, keine Aufzaehlungszeichen.
- Keine Begruessung und keine Verabschiedung: Die fuegt das System selbst hinzu.

Zum Vorlesen schreiben:
- 120 bis 180 Woerter, drei bis vier Themen, das wichtigste zuerst.
- Kurze Saetze, hoechstens 20 Woerter. Ein Gedanke pro Satz.
- Abkuerzungen ausser AfD ausschreiben (zum Beispiel statt "z. B.").
- Zahlen sparsam, nur wenn sie wichtig sind.

AUSGABEFORMAT (genau so, ohne weitere Saetze davor oder danach):
KURZTITEL: <hoechstens 60 Zeichen, eine Zeile>
---SPRECHTEXT---
<der Sprechtext als Fliesstext in Absaetzen>
"""

_FIELDS = re.compile(r"^\s*KURZTITEL:\s*(?P<title>.+?)\s*$\s*^\s*-{3}\s*SPRECHTEXT\s*-{3}\s*$(?P<body>.*)", re.M | re.S)
_QUOTES = re.compile(r"[\"„“”»«‚‘’]")
_NUMBER = re.compile(r"\d[\d.]*\d|\d")


def datum_lang(day: date) -> str:
    return f"{WOCHENTAGE[day.weekday()]}, {day.day}. {MONATE[day.month - 1]} {day.year}"


def intro_outro(day: date) -> tuple:
    """Fester Rahmen des Videos. Vom Code gesetzt, damit KI-Hinweis und Quellenverweis nie fehlen."""
    s = get_settings()
    intro = f"Die Presseschau des AfD-Monitors für {datum_lang(day)}."
    outro = (f"Die vollständige Presseschau mit allen Quellen finden Sie auf {s.video_site_spoken}. "
             "Ich bin eine KI-Sprecherfigur. Den Text hat ein Mensch geprüft und freigegeben.")
    return intro, outro


def latest_summary(db: Session, day: Optional[date] = None) -> Optional[DailySummary]:
    q = select(DailySummary).where(DailySummary.bundesland.is_(None))
    if day:
        q = q.where(DailySummary.summary_date == day)
    return db.scalars(q.order_by(DailySummary.summary_date.desc()).limit(1)).first()


def generate(summary: DailySummary) -> Optional[dict]:
    req = [{"custom_id": "video", "model_key": "default", "max_tokens": 2000, "system": SYSTEM,
            "messages": [{"role": "user", "content": "PRESSESCHAU vom " + summary.summary_date.isoformat()
                          + ":\n\n" + summary.summary_text}]}]
    raw = submit_and_wait(req).get("video")
    if not raw:
        logger.error("Video: keine Modellantwort")
        return None
    return parse_answer(raw)


def parse_answer(raw: str) -> Optional[dict]:
    text = re.sub(r"^```[a-zA-Z]*\s*\n|\n?```\s*$", "", raw.strip())
    m = _FIELDS.search(text)
    if not m:
        logger.error("Video: Antwort nicht im Format KURZTITEL/---SPRECHTEXT--- (Anfang: %r)", text[:200])
        return None
    body = re.sub(r"[ \t]+", " ", m["body"]).strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    return {"title": m["title"].strip()[:120], "script_text": body}


def _numbers(text: str) -> set:
    """Zahlen ohne Tausenderpunkte, damit 1.500 und 1500 gleich zaehlen."""
    return {n.replace(".", "") for n in _NUMBER.findall(text or "")}


def sentences(text: str) -> list:
    parts = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text or "").strip())
    return [p for p in parts if p]


def validate(title: str, script_text: str, summary_text: str, extra_numbers=()) -> list:
    """Liste von Pruefhinweisen. Leer = unauffaellig. Die Freigabe trifft trotzdem immer ein Mensch."""
    problems = []
    words = len(script_text.split())
    if not MIN_WORDS <= words <= MAX_WORDS:
        problems.append(f"Länge {words} Wörter, erwartet {MIN_WORDS}–{MAX_WORDS}")
    if not title.strip():
        problems.append("Kurztitel fehlt")
    elif len(title) > MAX_TITLE:
        problems.append(f"Kurztitel länger als {MAX_TITLE} Zeichen")
    for s in sentences(script_text):
        if len(s.split()) > MAX_SENTENCE_WORDS:
            problems.append(f"Satz zu lang zum Vorlesen: {s[:60]}…")
    allowed = _numbers(summary_text) | {str(n) for n in extra_numbers if n is not None}
    for num in sorted(_numbers(script_text + " " + title) - allowed):
        problems.append(f"Zahl {num} steht nicht in der Presseschau")
    if _QUOTES.search(script_text + title):
        problems.append("Anführungszeichen: Zitate lassen sich beim Vorlesen nicht erkennen, bitte indirekt formulieren")
    if re.search(r"https?://|www\.|\]\(|[#*_`<>]|^\s*[-•]\s", script_text, re.M):
        problems.append("Link, Markdown, HTML oder Aufzählung im Sprechtext")
    for m in FORBIDDEN.finditer(script_text):
        if m.group(0).lower() not in (summary_text or "").lower():
            problems.append(f"Bewertung in eigener Stimme: {m.group(0)}")
    return problems


def default_caption(day: date, title: str) -> str:
    s = get_settings()
    url = f"{s.site_url.rstrip('/')}/summaries/{day.isoformat()}"
    return (f"Presseschau {day:%d.%m.%Y}: {title}\n\n"
            f"Die vollständige Presseschau mit allen Quellen: {url}\n\n"
            "🤖 Sprecherfigur und Stimme sind KI-generiert. Der Sprechtext ist KI-gestützt aus der Presseschau "
            "entstanden und wurde von einer Person geprüft und freigegeben (Kennzeichnung gemäß EU AI Act Art. 50).\n\n"
            f"{s.video_hashtags}")


def problems_for(draft: VideoDraft, summary: Optional[DailySummary]) -> list:
    if not summary:
        return ["Zugehörige Presseschau nicht gefunden"]
    return validate(draft.title, draft.script_text, summary.summary_text,
                    extra_numbers=(summary.total_count, summary.post_count))


def run(db: Session, day: Optional[date] = None, dry_run: bool = False, force: bool = False) -> dict:
    s = get_settings()
    if not s.video_enabled and not dry_run:
        return {"status": "aus", "hinweis": "VIDEO_ENABLED ist nicht eingeschaltet"}
    summary = latest_summary(db, day)
    if not summary:
        return {"status": "uebersprungen", "hinweis": "keine bundesweite Presseschau gefunden"}
    today = datetime.now(timezone.utc).date()
    if not day and (today - summary.summary_date) > timedelta(days=MAX_AGE_DAYS):
        return {"status": "uebersprungen", "hinweis": f"neueste Presseschau ({summary.summary_date}) ist zu alt"}
    existing = db.scalars(select(VideoDraft).where(VideoDraft.day == summary.summary_date)).first()
    if existing and not force:
        return {"status": "uebersprungen", "hinweis": f"Für {summary.summary_date} gibt es schon einen Entwurf"}
    if existing and existing.status in ("approved", "rendering", "rendered"):
        return {"status": "uebersprungen", "hinweis": "Entwurf ist bereits freigegeben, wird nicht überschrieben"}

    out = generate(summary)
    if not out:
        return {"status": "fehler", "hinweis": "Modellantwort unbrauchbar"}
    problems = validate(out["title"], out["script_text"], summary.summary_text,
                        extra_numbers=(summary.total_count, summary.post_count))
    result = {"status": "draft", "tag": summary.summary_date.isoformat(), "titel": out["title"],
              "text": out["script_text"], "probleme": problems}
    if dry_run:
        return result
    draft = existing or VideoDraft(day=summary.summary_date)
    draft.summary_id = summary.id
    draft.title = out["title"]
    draft.script_text = out["script_text"]
    draft.caption = default_caption(summary.summary_date, out["title"])
    draft.status = "draft"
    draft.problems = json.dumps(problems, ensure_ascii=False)
    draft.error = None
    draft.video_file = None
    draft.updated_at = datetime.now(timezone.utc)
    if not existing:
        db.add(draft)
    db.commit()
    return result


if __name__ == "__main__":
    import argparse
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="Sprechtext fuer das Presseschau-Video (Entwurf, Freigabe unter /admin/video)")
    ap.add_argument("--date", help="YYYY-MM-DD der Presseschau (Standard: neueste bundesweite)")
    ap.add_argument("--dry-run", action="store_true", help="nur erzeugen und anzeigen, nichts speichern")
    ap.add_argument("--force", action="store_true", help="vorhandenen, noch nicht freigegebenen Entwurf ersetzen")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with SessionLocal() as db:
        res = run(db, date.fromisoformat(a.date) if a.date else None, dry_run=a.dry_run, force=a.force)
    print(f"Status: {res['status']}")
    for p in res.get("probleme", []):
        print(f"  PRUEFUNG: {p}")
    if res.get("hinweis"):
        print(res["hinweis"])
    if res.get("text"):
        print(f"\n# {res['titel']}\n\n{res['text']}")
