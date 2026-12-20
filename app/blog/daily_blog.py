"""Blog-Agent: macht aus den Tagesdaten einen Blogbeitrag.

Ablauf (jeder Schritt einzeln pruefbar):
1. collect_facts   -- deterministisch aus der Datenbank, KEINE KI. Das Ergebnis ist die einzige Wissensquelle des Modells.
2. generate        -- das Modell schreibt Titel, Anreisser und Text als JSON, nur auf Basis der Fakten.
3. validate        -- Code prueft den Text: erfundene Zahlen, fremde Links, Laenge, verbotene Formulierungen.
4. speichern       -- immer als Entwurf; erzeugt wird per Knopf unter /admin/redaktion, dort auch geprueft und freigegeben.
                       Oeffentlich gibt es den Blog nicht mehr; freigegebene Tagesberichte gehen nur per Newsletter raus.

Leitplanken:
- Nur Kennzahlen und oeffentliche Kanaele, keine Einzelpersonen-Profile, keine Reply-Texte oder Handles von Nutzern.
- Einstufungen ("rechtsextrem" o. ae.) nur, wenn sie in den Fakten als Quellenaussage stehen; sonst verboten.
- Die Schlusszeile haengt der Code an, nicht das Modell.
- Pro Tag hoechstens ein Beitrag (AppState-Schluessel blog:<datum>).

Aufruf:
    python -m app.blog.daily_blog [--date YYYY-MM-DD] [--dry-run] [--force]
"""
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.llm_batch import submit_and_wait
from app.models import (AppState, CoordinationCluster, DailySummary, Post, PostReaction,
                        PostReplyAnalysis)
from app.textclean import html_to_text

logger = logging.getLogger(__name__)

MIN_BODY, MAX_BODY = 600, 9000
FORBIDDEN = re.compile(r"\b(rechtsextrem\w*|faschist\w*|nazi\w*|verfassungsfeindlich\w*)\b", re.I)

_BASE_RULES = """\
Du schreibst fuer den Blog des AfD-Monitors einen Tagesbericht auf Deutsch.
Du bekommst einen FAKTENBLOCK. Er ist deine einzige Wissensquelle.

Harte Regeln fuer alle Tatsachen:
- Verwende nur Zahlen, Namen und Links aus dem Faktenblock. Erfinde nichts, runde nicht um, rechne nichts hinzu.
- Keine Zitate, die nicht woertlich im Faktenblock stehen. Keine erfundenen Aeusserungen, keine unterstellten Motive als Tatsache.
- Einstufungen wie "rechtsextrem", "faschistisch" oder "verfassungsfeindlich" nur, wenn sie im Faktenblock als Aussage einer Quelle stehen, und dann mit Nennung der Quelle.
- Schaetzungen (Stimmungs- oder Antwortanalysen) kennzeichnest du ausdruecklich als Schaetzung einer KI an einer Stichprobe.
- Keine Links ausser denen im Faktenblock, kein HTML, keine Bilder.
- Keine Aufrufe zu Gewalt oder zu Handlungen gegen Personen. Keine Angriffe auf Privatpersonen, auf Waehlerinnen und Waehler oder auf Gruppen wegen Herkunft, Religion oder aehnlicher Merkmale.
"""

_TONE_SACHLICH = """\
Ton: ruhig, nachvollziehbar, kein Alarmismus. 350 bis 700 Woerter, Markdown mit Zwischenueberschriften (##).
"""

_TONE_BISSIG = """\
Aufbau und Ton:
- Teil 1, Ueberschrift "## Die Fakten": nuechtern und belegt, nur die Tagesdaten. 200 bis 350 Woerter.
- Teil 2, Ueberschrift "## Kommentar": ausdruecklich als Meinung erkennbar, in der ersten Person erlaubt. Hier darfst du bissig, ironisch und zugespitzt sein, aus der Haltung heraus: gegen die AfD und ihre Politik, fuer eine freie, offene, wehrhafte Demokratie, fuer Grundrechte und Menschenwuerde. 150 bis 300 Woerter.
- Der Biss richtet sich gegen oeffentliche Aussagen, Kampagnen, Taktiken und Politik der Partei und ihres Umfelds, nie gegen Privatpersonen, Wahlende oder Gruppen als solche. Ironie, Spott ueber Widersprueche und Rhetorik, klare Kante: ja. Beschimpfungen, Entmenschlichung, Hass: nein.
- Jede Spitze muss auf einer Tatsache aus dem Faktenblock ruhen. Kein Pathos ohne Beleg, keine Verallgemeinerung ueber "die" Mitglieder oder Anhaenger.
- Schliesse mit einem Satz, der zum Hinschauen, Widersprechen oder Mitmachen in der Demokratie einlaedt, ohne konkrete Personen zu nennen.
"""

_TONE_SATIRE = """\
Diesmal schreibst du KEINEN Bericht, sondern eine kurze SATIRE auf den Tag: eine Glosse, die die Ereignisse des
Tages aus dem Faktenblock ironisch ueberspitzt. Haltung: gegen die AfD und ihre Politik, fuer eine freie, offene,
wehrhafte Demokratie, Grundrechte und Menschenwuerde. 300 bis 600 Woerter, Markdown, hoechstens zwei Zwischenueberschriften (##).

Was erlaubt ist:
- Ironie, Uebertreibung, absurde Vergleiche, Wortspiele, gespielte Begeisterung, Spott ueber Widersprueche,
  Rhetorik, Kampagnen und Taktiken -- solange jede Pointe auf einem Ereignis aus dem Faktenblock ruht.
- Frei erfundene Rahmen, die offensichtlich erfunden sind: ein fiktives "Ministerium fuer gefuehlte Wahrheiten",
  ein Wetterbericht der Stimmungslage, ein Sportkommentar zum Kanal-Wettbewerb. Fiktive Institutionen duerfen
  keiner echten Behoerde, Partei, Zeitung oder Organisation zum Verwechseln aehneln.

Was verboten ist (das ist wichtig, weil Satire leicht als Screenshot ohne Kontext weiterwandert):
- KEINE erfundenen Zitate oder Aeusserungen echter Personen, auch nicht ironisch, auch nicht als "koennte gesagt haben".
  Woertliche Zitate nur, wenn sie exakt so im Faktenblock stehen.
- KEINE erfundenen Zahlen, Ereignisse, Umfragen oder Daten, die man fuer echt halten koennte. Zahlen nur aus dem Faktenblock.
- Keine Witze ueber Aussehen, Krankheit, Herkunft, Familie oder Privatleben von Personen. Keine Schmaehungen und
  Beleidigungen; gespottet wird ueber Aussagen und Politik, nicht ueber Menschen als solche.
- Keine Verharmlosung oder Pointen mit Bezug auf den Nationalsozialismus, den Holocaust oder Gewalttaten.
- Kein Spott ueber Waehlerinnen und Waehler, Mitglieder als Gruppe, Gefluechtete oder andere Gruppen.
- Keine Aufrufe zu Handlungen gegen Personen.

Der Titel beginnt mit "Satire: ". Schliesse mit einem kurzen, ernst gemeinten Satz, der zum Hinschauen und
Widersprechen einlaedt.
"""

_OUTPUT = """\

AUSGABEFORMAT (genau so, ohne JSON, ohne Code-Zaeune, ohne weitere Saetze davor oder danach):
TITEL: <Titel in einer Zeile>
ANRISS: <1 bis 2 Saetze in einer Zeile>
---TEXT---
<der Beitrag in Markdown, beliebig viele Zeilen>
"""


def system_prompt(tone: str) -> str:
    part = {"bissig": _TONE_BISSIG, "satire": _TONE_SATIRE}.get(tone, _TONE_SACHLICH)
    return _BASE_RULES + "\n" + part + _OUTPUT


SATIRE_LABEL = ("*Satire. Dieser Text überspitzt die Ereignisse des Tages bewusst. Die Tatsachen dahinter stehen "
                "in der [Presseschau vom {date}]({url}). Zitate und Zahlen stammen ausschließlich aus den erhobenen Daten.*")
_QUOTE = re.compile(r"[„\"»“]([^„\"»«“”]{12,}?)[“\"«”]")


SYSTEM = system_prompt("sachlich")      # Rueckwaertskompatibel (Tests); der Lauf nutzt system_prompt(BLOG_TONE)


# ── 1. Fakten ────────────────────────────────────────────────────────────────

def _bounds(day: date):
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def collect_facts(db: Session, day: date) -> dict:
    start, end = _bounds(day)
    facts: dict = {"datum": day.isoformat(), "links": []}

    summary = db.scalars(select(DailySummary).where(DailySummary.summary_date == day)
                         .where(DailySummary.bundesland.is_(None)).execution_options(entwuerfe=True)).first()
    facts["zusammenfassung"] = summary.summary_text if summary else None
    facts["beitraege_in_zusammenfassung"] = summary.post_count if summary else 0

    day_posts = (Post.published_at >= start, Post.published_at < end, Post.is_filtered_out.is_(False))
    facts["beitraege_gesamt"] = db.scalar(select(func.count()).select_from(Post).where(*day_posts)) or 0
    facts["nach_quelle"] = {k: n for k, n in db.execute(
        select(Post.source, func.count()).where(*day_posts).group_by(Post.source)
        .order_by(func.count().desc()).limit(8)).all()}
    facts["umfeld_beitraege"] = db.scalar(
        select(func.count()).select_from(Post).where(*day_posts, Post.category == "umfeld")) or 0
    facts["aktivste_kanaele"] = [{"kanal": c, "beitraege": n} for c, n in db.execute(
        select(Post.channel_or_account, func.count()).where(*day_posts)
        .group_by(Post.channel_or_account).order_by(func.count().desc()).limit(5)).all()]

    # Resonanz: Beitraege mit den meisten Reaktionen (nur Kennzahlen, kein Reply-Text)
    total = (func.coalesce(PostReaction.like_count, 0) + func.coalesce(PostReaction.retweet_count, 0)
             + func.coalesce(PostReaction.reply_count, 0))
    top = db.execute(select(Post, PostReaction).join(PostReaction, PostReaction.post_id == Post.id)
                     .where(*day_posts).order_by(total.desc()).limit(5)).all()
    facts["resonanz"] = []
    for p, r in top:
        if not (r.like_count or r.retweet_count or r.reply_count):
            continue
        row = {"kanal": p.channel_or_account, "auszug": html_to_text(p.text)[:200],
               "likes": r.like_count or 0, "reposts": r.retweet_count or 0, "antworten": r.reply_count or 0}
        if p.url:
            row["link"] = p.url
            facts["links"].append(p.url)
        facts["resonanz"].append(row)

    # Antwort-Analyse: nur Summen, nur wenn die Stichprobe gross genug ist
    agg = db.execute(select(func.sum(PostReplyAnalysis.sample_size), func.sum(PostReplyAnalysis.n_fremdenfeindlich),
                            func.sum(PostReplyAnalysis.n_extrem), func.count())
                     .join(Post, Post.id == PostReplyAnalysis.post_id).where(*day_posts)).one()
    if agg[0] and agg[0] >= 50:
        n = int(agg[0])
        facts["antwort_schaetzung"] = {
            "beitraege_untersucht": int(agg[3]), "antworten_in_stichprobe": n,
            "anteil_fremdenfeindlich_prozent": round(100 * (agg[1] or 0) / n),
            "anteil_extrem_prozent": round(100 * (agg[2] or 0) / n),
            "hinweis": "KI-Schaetzung an einer Stichprobe, kein Befund ueber einzelne Personen"}

    clusters = db.scalars(select(CoordinationCluster).where(CoordinationCluster.last_seen_at >= start,
                                                            CoordinationCluster.last_seen_at < end,
                                                            CoordinationCluster.is_alert.is_(True))).all()
    facts["koordination_auffaelligkeiten"] = [{"beitraege": c.post_count, "quellen": c.source_count,
                                               "grund": c.alert_reason} for c in clusters[:3]]
    facts["links"].append(get_settings().site_url)
    return facts


# ── 2. Modell ────────────────────────────────────────────────────────────────

def generate(facts: dict, tone: Optional[str] = None) -> Optional[dict]:
    req = [{"custom_id": "blog", "model_key": "default", "max_tokens": 8000,
            "system": system_prompt(tone or get_settings().blog_tone),
            "messages": [{"role": "user", "content":
                          "FAKTENBLOCK:\n" + json.dumps(facts, ensure_ascii=False, indent=1)}]}]
    raw = submit_and_wait(req).get("blog")
    if not raw:
        logger.error("Blog: keine Modellantwort im Batch-Ergebnis (Request fehlgeschlagen, abgelaufen oder leer)")
        return None
    data = parse_answer(raw)
    if data is None:
        logger.error("Blog: Antwort hat weder das Format TITEL/ANRISS/---TEXT--- noch gueltiges JSON (%d Zeichen). "
                     "Anfang: %r ... Ende: %r", len(raw), raw[:200], raw[-200:])
        return None
    missing = [k for k in ("title", "excerpt", "body_md") if not (isinstance(data.get(k), str) and data[k].strip())]
    if missing:
        logger.error("Blog: Antwort ohne Felder %s (vorhanden: %s)", missing, sorted(data))
        return None
    return {k: data[k].strip() for k in ("title", "excerpt", "body_md")}


_FIELDS = re.compile(r"^\s*TITEL:\s*(?P<title>.+?)\s*$\s*^\s*ANRISS:\s*(?P<excerpt>.+?)\s*$\s*^\s*-{3}\s*TEXT\s*-{3}\s*$(?P<body>.*)",
                     re.M | re.S)


def parse_answer(raw: str) -> Optional[dict]:
    """Bevorzugt das Textformat (kein Escaping noetig), faellt auf JSON zurueck."""
    text = _strip_fences(raw)
    m = _FIELDS.search(text)
    if m:
        return {"title": m["title"], "excerpt": m["excerpt"], "body_md": m["body"].strip("\n")}
    return _parse_json(raw)


def _strip_fences(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*\n", "", text)
    return re.sub(r"\n?```\s*$", "", text).strip()


def _parse_json(raw: str) -> Optional[dict]:
    """JSON mit Code-Zaeunen, Text drumherum, echten Zeilenumbruechen in Strings -- und als letzte Rettung
    JSON mit unmaskierten Anfuehrungszeichen im Text (z. B. „Brandmauer" mit geradem Schlusszeichen)."""
    text = _strip_fences(raw)
    for cand in (text, text[text.find("{"):text.rfind("}") + 1] if "{" in text and "}" in text else ""):
        try:
            data = json.loads(cand, strict=False)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    m = re.search(r'"title"\s*:\s*"(?P<title>.*?)"\s*,\s*"excerpt"\s*:\s*"(?P<excerpt>.*?)"\s*,\s*'
                  r'"body_md"\s*:\s*"(?P<body>.*)"\s*}\s*$', text, re.S)
    if not m:
        return None

    def unesc(v):
        return v.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t").replace("\\\\", "\\")
    return {"title": unesc(m["title"]), "excerpt": unesc(m["excerpt"]), "body_md": unesc(m["body"])}


# ── 3. Pruefung ──────────────────────────────────────────────────────────────

def validate(post: dict, facts: dict, tone: Optional[str] = None) -> list:
    """Gibt eine Liste von Problemen zurueck. Leer = darf automatisch veroeffentlicht werden."""
    problems = []
    tone = tone or get_settings().blog_tone
    if tone == "satire":
        if not post["title"].lower().startswith("satire"):
            problems.append('Titel beginnt nicht mit "Satire:"')
        fact_low = json.dumps(facts, ensure_ascii=False).lower()
        for q in _QUOTE.findall(post["body_md"]):
            if q.strip().lower() not in fact_low:
                problems.append(f"Zitat steht nicht im Faktenblock: {q[:50]}")
    if tone == "bissig":
        # Meinung muss als Meinung erkennbar sein, Tatsachen davon getrennt
        if not re.search(r"^##\s+Die Fakten\s*$", post["body_md"], re.M) or not re.search(r"^##\s+Kommentar\s*$", post["body_md"], re.M):
            problems.append('Abschnitte "Die Fakten" und "Kommentar" fehlen')
    body = post["body_md"]
    if not MIN_BODY <= len(body) <= MAX_BODY:
        problems.append(f"Laenge {len(body)} ausserhalb {MIN_BODY}-{MAX_BODY}")
    if len(post["title"]) > 100:
        problems.append("Titel zu lang")
    fact_text = json.dumps(facts, ensure_ascii=False)
    fact_numbers = set(re.findall(r"\d+", fact_text))
    for num in set(re.findall(r"\d+", body)):
        if num not in fact_numbers and not (len(num) == 4 and num.startswith("20")):
            problems.append(f"Zahl {num} steht nicht im Faktenblock")
    allowed = set(facts.get("links", []))
    for url in re.findall(r"https?://[^\s)>\]]+", body):
        if url.rstrip(".,") not in allowed:
            problems.append(f"Fremder Link: {url[:60]}")
    # Der Text stammt aus einem Modell, das Feed-Inhalte liest (Prompt-Injection moeglich) und landet in statischem HTML:
    # kein rohes HTML, keine Bilder, Link-Ziele nur aus dem Faktenblock.
    if re.search(r"<\s*[a-zA-Z/!]", body):
        problems.append("Rohes HTML im Text")
    if re.search(r"!\[", body):
        problems.append("Bild im Text")
    for target in re.findall(r"\]\(([^)\s]*)", body):
        if target.rstrip(".,") not in allowed:
            problems.append(f"Link-Ziel nicht erlaubt: {target[:60]}")
    for m in FORBIDDEN.finditer(body):
        if m.group(0).lower() not in fact_text.lower():
            problems.append(f"Bewertung in eigener Stimme: {m.group(0)}")
    return problems


def monitor_footer() -> str:
    """Schlusszeile mit Link zum Monitor; vom Code angehaengt, nie vom Modell."""
    return f"**Demokratie braucht Transparenz** – [{get_settings().site_url.rstrip('/').split('://')[-1]}]({get_settings().site_url})"


# ── 4. Lauf ──────────────────────────────────────────────────────────────────

def run(db: Session, day: Optional[date] = None, dry_run: bool = False, force: bool = False,
        satire: bool = False, publisher: Optional[str] = None) -> dict:
    """publisher gesetzt (Admin: "monitor"): erzeugt unabhaengig von BLOG_PUBLISHER und BLOG_SATIRE."""
    s = get_settings()
    target = publisher or s.blog_publisher
    day = day or (datetime.now(timezone.utc).date() - timedelta(days=1))
    kind = "satire" if satire else "tagesbericht"
    tone = "satire" if satire else s.blog_tone
    key = f"blog-satire:{day.isoformat()}" if satire else f"blog:{day.isoformat()}"
    if satire and not s.blog_satire and not dry_run and not publisher:
        return {"status": "aus", "hinweis": "BLOG_SATIRE ist nicht eingeschaltet"}
    if not target and not dry_run:
        return {"status": "aus", "hinweis": "BLOG_PUBLISHER ist leer"}
    if not force and db.get(AppState, key):
        return {"status": "uebersprungen", "hinweis": f"Fuer {day} existiert schon ein Beitrag"}

    facts = collect_facts(db, day)
    if not facts["zusammenfassung"] and facts["beitraege_gesamt"] < 10:
        return {"status": "uebersprungen", "hinweis": "zu wenig Daten fuer einen Beitrag"}
    post = generate(facts, tone)
    if not post:
        return {"status": "fehler", "hinweis": "Modellantwort unbrauchbar"}
    problems = validate(post, facts, tone)   # nur den Modelltext pruefen, die Kennzeichnung haengt der Code danach an
    if satire:
        if not post["title"].lower().startswith("satire"):
            post["title"] = "Satire: " + post["title"]
        url = f"{s.site_url.rstrip('/')}/summaries/{day.isoformat()}"
        post["body_md"] = SATIRE_LABEL.format(date=f"{day:%d.%m.%Y}", url=url) + "\n\n" + post["body_md"].strip()
        post["extra_tags"] = ["satire"]
    post["body_md"] = post["body_md"].rstrip() + "\n\n---\n\n" + monitor_footer()
    post["day"] = day
    post["kind"] = kind
    status = "draft"   # nie automatisch live: Freigabe unter /admin/redaktion (Probleme stehen im Ergebnis)
    result = {"status": status, "probleme": problems, "titel": post["title"], "text": post["body_md"]}
    if dry_run:
        return result

    from app.blog.publishers import publish_all
    results, errors = publish_all(target, post, status)
    result["ziel"] = ", ".join(results)
    result["fehler"] = errors          # z. B. GitLab-Spiegel gescheitert, obwohl lokal deployt wurde
    for e in errors:
        logger.error("Blog-Ziel fehlgeschlagen: %s", e)
    value = json.dumps({"ziel": result["ziel"], "status": status, "probleme": problems, "fehler": errors}, ensure_ascii=False)
    row = db.get(AppState, key)
    if row:
        row.value, row.updated_at = value, datetime.now(timezone.utc)
    else:
        db.add(AppState(key=key, value=value))
    db.commit()
    return result


if __name__ == "__main__":
    import argparse
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="Blog-Agent: Tagesbericht aus den Tagesdaten")
    ap.add_argument("--date", help="YYYY-MM-DD (Standard: gestern, UTC)")
    ap.add_argument("--dry-run", action="store_true", help="nur erzeugen und anzeigen, nichts veroeffentlichen/speichern")
    ap.add_argument("--force", action="store_true", help="auch wenn fuer den Tag schon ein Beitrag existiert")
    ap.add_argument("--satire", action="store_true", help="gekennzeichnete Satire statt Tagesbericht (BLOG_SATIRE=true)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with SessionLocal() as db:
        res = run(db, date.fromisoformat(a.date) if a.date else None, dry_run=a.dry_run, force=a.force,
                  satire=a.satire)
    print(f"Status: {res['status']}")
    for p in res.get("probleme", []):
        print(f"  PRUEFUNG: {p}")
    for e in res.get("fehler", []):
        print(f"  FEHLER: {e}")
    if res.get("hinweis"):
        print(res["hinweis"])
    if a.dry_run and res.get("text"):
        print(f"\n# {res['titel']}\n\n{res['text']}")
    if res.get("ziel"):
        print(f"Ziel: {res['ziel']}")
