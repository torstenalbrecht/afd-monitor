"""Automatische Analyse parlamentarischer Anfragen der AfD.

Erkennt Muster in Kleinen Anfragen:
- Themencluster (welche Politikbereiche werden besonders oft abgefragt)
- Zeitliche Trends (wann häufen sich Anfragen zu bestimmten Themen)
- Wiederholungsmuster (ähnliche Anfragen über Zeit)
- Vergleich: AfD vs. andere Fraktionen im selben Themenbereich

Nutzt Ollama (qwen2.5:7b) für Themen-Klassifikation.
"""
import json
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Post

logger = logging.getLogger(__name__)

# Themencluster für parlamentarische Anfragen
THEMEN_KATEGORIEN = {
    "Migration & Asyl":       ["migration", "asyl", "flüchtling", "abschiebung", "remigration",
                                "ausländer", "einwanderung", "aufenthalts", "grenzschutz"],
    "Innere Sicherheit":      ["kriminalität", "polizei", "sicherheit", "terrorismus", "extremismus",
                                "verfassungsschutz", "bnd", "straftat"],
    "Wirtschaft & Energie":   ["energie", "wirtschaft", "inflation", "haushalt", "steuern",
                                "bürgergeld", "mindestlohn", "subvention", "förderung"],
    "Außenpolitik":           ["ukraine", "russland", "nato", "eu", "sanktion", "außenpolitik",
                                "china", "israel", "nahost"],
    "Gesundheit":             ["corona", "impfung", "gesundheit", "krankenhaus", "pflege",
                                "rki", "pandemie"],
    "Bildung & Familie":      ["bildung", "schule", "kinder", "jugend", "familie", "gender",
                                "frühkindlich"],
    "Medien & Meinungsfreiheit": ["medien", "öffentlich-rechtlich", "ard", "zdf", "pressefreiheit",
                                   "zensur", "meinungsfreiheit"],
    "Klimapolitik":           ["klima", "co2", "erneuerbar", "windkraft", "solar",
                                "klimaschutz", "umwelt"],
    "Justiz & Recht":         ["justiz", "gericht", "verfassung", "grundgesetz", "recht",
                                "richter", "bundesanwalt"],
}


def _kategorisiere(text: str) -> list[str]:
    """Ordnet einen Text Themenkategorien zu."""
    text_lower = text.lower()
    gefunden = []
    for kategorie, keywords in THEMEN_KATEGORIEN.items():
        if any(kw in text_lower for kw in keywords):
            gefunden.append(kategorie)
    return gefunden or ["Sonstiges"]


def _llm_zusammenfassung(texte: list[str], thema: str) -> str:
    """Lässt Ollama eine Muster-Zusammenfassung erstellen."""
    s = get_settings()
    if not s.ollama_base_url:
        return ""
    sample = "\n---\n".join(texte[:5])
    prompt = (
        f"Analysiere diese {len(texte)} parlamentarischen Kleinen Anfragen der AfD "
        f"zum Thema '{thema}':\n\n{sample}\n\n"
        f"Erkenne in 2-3 Sätzen: Welches übergeordnete Anliegen steckt dahinter? "
        f"Welche Narrative oder Framings werden verwendet? "
        f"Antworte auf Deutsch, sachlich und journalistisch."
    )
    try:
        r = httpx.post(
            f"{s.ollama_base_url}/api/generate",
            json={"model": s.ollama_model_default or "qwen2.5:7b",
                  "prompt": prompt, "stream": False},
            timeout=60,
        )
        if r.status_code == 200:
            return r.json().get("response", "").strip()
    except Exception as e:
        logger.debug("Ollama Fehler: %s", e)
    return ""


def analyse_anfragen(db: Session, tage: int = 90) -> dict:
    """Analysiert parlamentarische Anfragen der letzten N Tage."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=tage)

    # Alle Bundestag-Posts (Kleine Anfragen, Anträge)
    posts = list(db.scalars(
        select(Post)
        .where(Post.source == "bundestag")
        .where(Post.published_at >= cutoff)
        .where(Post.is_filtered_out.is_(False))
    ))

    if not posts:
        return {"fehler": "Keine Bundestag-Posts gefunden"}

    # Themen-Klassifikation
    themen_posts: dict[str, list] = defaultdict(list)
    for p in posts:
        kategorien = _kategorisiere(p.text)
        for k in kategorien:
            themen_posts[k].append(p)

    # Top-Themen
    themen_count = {k: len(v) for k, v in themen_posts.items()}
    top_themen   = sorted(themen_count.items(), key=lambda x: x[1], reverse=True)

    # Zeitlicher Verlauf: Anfragen pro Woche
    wochen: dict[str, int] = defaultdict(int)
    for p in posts:
        if p.published_at:
            woche = p.published_at.strftime("%Y-W%V")
            wochen[woche] += 1

    # Häufigste Begriffe (einfache Frequenzanalyse)
    alle_woerter: list[str] = []
    for p in posts:
        woerter = re.findall(r'\b[a-zäöüß]{5,}\b', p.text.lower())
        alle_woerter.extend(woerter)

    stopwords = {"durch", "haben", "werden", "wurde", "einen", "einer",
                 "diese", "diese", "welche", "welchen", "keine", "nicht",
                 "sowie", "dabei", "deren", "ihrer", "diese", "bundes",
                 "anfrage", "kleine", "antrag", "drucksache", "frage"}
    haeufig = [(w, c) for w, c in Counter(alle_woerter).most_common(30)
               if w not in stopwords]

    # LLM-Analyse für Top-3-Themen
    themen_analyse = {}
    for thema, count in top_themen[:3]:
        texte = [p.text for p in themen_posts[thema]]
        themen_analyse[thema] = {
            "count":       count,
            "analyse":     _llm_zusammenfassung(texte, thema),
            "posts":       [{"text": p.text[:200], "url": p.url,
                             "date": p.published_at.strftime("%d.%m.%Y")
                                     if p.published_at else ""}
                            for p in sorted(themen_posts[thema],
                                            key=lambda x: x.published_at or datetime.min,
                                            reverse=True)[:5]],
        }

    result = {
        "zeitraum_tage":  tage,
        "gesamt_anfragen": len(posts),
        "top_themen":     top_themen[:10],
        "themen_analyse": themen_analyse,
        "wochentrend":    dict(sorted(wochen.items())[-12:]),
        "haeufige_begriffe": haeufig[:20],
        "erstellt_am":    datetime.now(timezone.utc).isoformat(),
    }

    # In DB cachen
    db.execute(text("""
        INSERT INTO anfragen_analyse_cache (zeitraum_tage, result_json, created_at)
        VALUES (:tage, :json, NOW())
        ON CONFLICT (zeitraum_tage) DO UPDATE SET
          result_json = EXCLUDED.result_json,
          created_at  = NOW()
    """), {"tage": tage, "json": json.dumps(result, ensure_ascii=False)})
    db.commit()
    logger.info("Anfragen-Analyse: %d Posts, %d Themen", len(posts), len(top_themen))
    return result


def get_cached_analyse(db: Session, tage: int = 90) -> dict | None:
    """Gibt gecachte Analyse zurück falls < 24h alt."""
    try:
        row = db.execute(text("""
            SELECT result_json, created_at FROM anfragen_analyse_cache
            WHERE zeitraum_tage = :tage
              AND created_at > NOW() - INTERVAL '24 hours'
        """), {"tage": tage}).first()
        if row:
            return json.loads(row[0])
    except Exception:
        pass
    return None
