"""Einmal im Projektordner ausfuehren:  python3 scripts/patch_redaktion.py

Stellt auf Veroeffentlichung von Hand um (Presseschau, Blog-Tagesbericht, Social-Posts) und entfernt die
KI-Hinweise an redaktionell geprueften Texten. Aendert bestehende Dateien nur an genau bekannten Stellen.
Erst werden ALLE Aenderungen geprueft; passt eine Stelle nicht, wird nichts geschrieben.
Mehrfaches Ausfuehren ist harmlos ("schon umgestellt").
"""
import re
import sys
from pathlib import Path

CHANGES = {}      # Pfad -> neuer Inhalt
REPORT = []


class Fehler(Exception):
    pass


def edit(path, marker, steps):
    """steps: Liste (alt, neu) fuer str.replace genau einmal, oder Funktion text->text."""
    p = Path(path)
    if not p.exists():
        raise Fehler(f"{path} fehlt")
    s = CHANGES.get(path, p.read_text(encoding="utf-8"))
    if marker and marker in s:
        REPORT.append(f"{path}: schon umgestellt")
        return
    for st in steps:
        if callable(st):
            s = st(s)
            continue
        old, new = st
        n = s.count(old)
        if n != 1:
            raise Fehler(f"{path}: Stelle {n}x statt 1x gefunden:\n    {old[:110]!r}")
        s = s.replace(old, new)
    CHANGES[path] = s
    REPORT.append(f"{path}: umgestellt")


def sub_once(pattern, repl, flags=re.S):
    def f(s):
        new, n = re.subn(pattern, repl, s, count=0, flags=flags)
        if n != 1:
            raise Fehler(f"Muster {n}x statt 1x gefunden: {pattern[:80]}")
        return new
    return f


FILTER = '''

# ── Presseschau-Entwuerfe sind oeffentlich unsichtbar ────────────────────────
# Jede ORM-Abfrage auf DailySummary sieht nur freigegebene Presseschauen (entwurf = false).
# Wer Entwuerfe braucht (Redaktion, Generator, Reparatur, Blog-Agent), setzt execution_options(entwuerfe=True).
from sqlalchemy import event as _event                      # noqa: E402
from sqlalchemy.orm import Session as _Session, with_loader_criteria as _with_loader_criteria  # noqa: E402


@_event.listens_for(_Session, "do_orm_execute")
def _nur_freigegebene_presseschau(state):
    if (state.is_select and not state.is_column_load and not state.is_relationship_load
            and not state.execution_options.get("entwuerfe", False)):
        state.statement = state.statement.options(
            _with_loader_criteria(DailySummary, DailySummary.entwurf.is_(False), include_aliases=True))
'''


def plan():
    # ── Modell: Entwurf-Status + Filter ─────────────────────────────────────────

    edit("app/models.py", "_nur_freigegebene_presseschau", [
        ('    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)\n'
         '    items: Mapped[List["SummaryItem"]] = relationship(back_populates="summary")\n',
         '    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)\n'
         '    # Redaktion (app/redaktion.py): neue Presseschauen sind Entwuerfe, oeffentlich erst nach Freigabe\n'
         '    entwurf: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")\n'
         '    ki_hinweis: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")   # Altbestand: ungeprueft veroeffentlicht\n'
         '    veroeffentlicht_am: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)\n'
         '    bearbeitet_am: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)\n'
         '    items: Mapped[List["SummaryItem"]] = relationship(back_populates="summary")\n'),
        lambda s: s.rstrip("\n") + "\n" + FILTER,
    ])

    # ── Generator: Entwurf anlegen ──────────────────────────────────────────────
    edit("app/pipeline/summarize.py", "entwurf=True", [
        ("            summary_text=text,\n        )",
         "            summary_text=text,\n            entwurf=True,              # erst nach Freigabe unter /admin/redaktion oeffentlich\n        )"),
        ("                    DailySummary.bundesland.is_(None) if land is None else DailySummary.bundesland == land,\n"
         "                ).limit(1))",
         "                    DailySummary.bundesland.is_(None) if land is None else DailySummary.bundesland == land,\n"
         "                ).limit(1).execution_options(entwuerfe=True))"),
    ])

    edit("app/summary_repair.py", "entwuerfe=True", [
        ("db.scalars(select(DailySummary.bundesland).where(_day_cond(day, from_day)))",
         "db.scalars(select(DailySummary.bundesland).where(_day_cond(day, from_day)).execution_options(entwuerfe=True))"),
        ("    ids = list(db.scalars(select(DailySummary.id).where(cond)))",
         "    ids = list(db.scalars(select(DailySummary.id).where(cond).execution_options(entwuerfe=True)))"),
        ("    return list(db.execute(q))", "    return list(db.execute(q.execution_options(entwuerfe=True)))"),
        ("                                   .where(_day_cond(day, from_day))))",
         "                                   .where(_day_cond(day, from_day)).execution_options(entwuerfe=True)))"),
    ])

    edit("app/health.py", "DailySummary.generated_at)).execution_options", [
        ('"summary": select(func.max(m.DailySummary.generated_at)),',
         '"summary": select(func.max(m.DailySummary.generated_at)).execution_options(entwuerfe=True),'),
    ])

    # ── Blog-Agent: immer Entwurf, kein KI-Hinweis ──────────────────────────────
    edit("app/blog/daily_blog.py", "Freigabe unter /admin/redaktion", [
        ("4. publish         -- Entwurf (Standard) oder veroeffentlicht (nur wenn BLOG_AUTO_PUBLISH=true UND keine Pruefung angeschlagen hat).",
         "4. publish         -- immer als Entwurf; geprueft, bearbeitet und veroeffentlicht wird von Hand unter /admin/redaktion."),
        ("- Die KI-Kennzeichnung haengt der Code an, nicht das Modell.",
         "- Die Schlusszeile haengt der Code an, nicht das Modell."),
        ('KI_LABEL = ("*Dieser Beitrag wurde mit Hilfe von KI (Anthropic Claude) aus den automatisch erhobenen Tagesdaten "\n'
         '            "des AfD-Monitors erstellt und von einer Person freigegeben oder automatisch geprueft "\n'
         '            "(Kennzeichnung gemäß EU AI Act Art. 50).*")\n', ""),
        ('    post["body_md"] = post["body_md"].rstrip() + "\\n\\n---\\n\\n" + KI_LABEL + "\\n\\n" + monitor_footer()',
         '    post["body_md"] = post["body_md"].rstrip() + "\\n\\n---\\n\\n" + monitor_footer()'),
        ('    auto = s.blog_satire_auto_publish if satire else s.blog_auto_publish\n'
         '    status = "published" if (auto and not problems) else "draft"',
         '    status = "draft"   # nie automatisch live: Freigabe unter /admin/redaktion (Probleme stehen im Ergebnis)'),
        ("                         .where(DailySummary.bundesland.is_(None))).first()",
         "                         .where(DailySummary.bundesland.is_(None)).execution_options(entwuerfe=True)).first()"),
    ])

    # ── main.py: alte Social-Draft-Seite raus, Redaktion rein, Texte ────────────
    edit("app/main.py", "_redaktion.init(templates)", [
        sub_once(r"\n# ═+\n# SOCIAL DRAFT\n# ═+\n.*?(?=\nfrom app import spenden as _spenden)", "\n"),
        ("app.include_router(_spenden.init(templates))\n",
         "app.include_router(_spenden.init(templates))\n"
         "from app import redaktion as _redaktion  # noqa: E402\n"
         "app.include_router(_redaktion.init(templates))\n"),
        ('"KI-gestützte Tagesauswertung"', '"Tagesauswertung"'),
        ("<description>Tägliche KI-gestützte Auswertung öffentlicher AfD-Kanäle.</description>",
         "<description>Tägliche Presseschau zu öffentlichen AfD-Kanälen.</description>"),
    ])

    # ── Templates ───────────────────────────────────────────────────────────────
    edit("app/templates/base.html", "/admin/redaktion", [
        ("{% block description %}Tagesaktuelle KI-gestuetzte Auswertung oeffentlicher AfD-Kanaele nach Bundesland.{% endblock %}",
         "{% block description %}Tagesaktuelle Auswertung oeffentlicher AfD-Kanaele nach Bundesland.{% endblock %}"),
        ('  <nav class="admin-nav">\n', '  <nav class="admin-nav">\n    <a href="/admin/redaktion"><strong>&#9998; Redaktion</strong></a>\n'),
        ('    <a href="/admin/social-draft">&#128247; Social Draft</a>\n', ""),
        sub_once(r'    <p class="footer-ki">\n.*?</p>\n',
                 '    <p class="footer-ki">\n'
                 '      Presseschau und Blog werden redaktionell geprüft. Einzelne automatische Kurztexte, etwa zu YouTube-Videos,\n'
                 '      entstehen mit KI-Unterstützung. <a href="/methodik#ki">Wie wir Sprachmodelle einsetzen</a>\n'
                 '    </p>\n'),
    ])

    edit("app/templates/index.html", "so arbeiten wir</a></p>", [
        ('    <p class="home-sub">Öffentliche AfD-Kanäle · täglich · KI-gestützt ·\n'
         '      <a href="/datenschutz#ki">KI-generiert</a></p>',
         '    <p class="home-sub">Öffentliche AfD-Kanäle · täglich · mit Quellen ·\n'
         '      <a href="/methodik">so arbeiten wir</a></p>'),
    ])

    edit("app/templates/presse.html", "redaktionell geprüft veröffentlicht", [
        ("KI-erzeugte Texte sind als solche gekennzeichnet.",
         "Presseschau und Blogbeiträge werden redaktionell geprüft veröffentlicht."),
    ])

    edit("app/templates/datenschutz.html", "Redaktionell geprüfte Texte", [
        sub_once(r"    <li>\n      <strong>Tagesauswertungen / Presseschauen:</strong>.*?</li>\n",
                 "    <li>\n      <strong>Redaktionell geprüfte Texte:</strong> Entwürfe für die tägliche Presseschau und den\n"
                 "      Tagesbericht im Blog werden mit Anthropic Claude aus öffentlichen Quellen erstellt. Veröffentlicht\n"
                 "      werden sie erst, nachdem ein Mensch sie geprüft, bei Bedarf bearbeitet und freigegeben hat; die\n"
                 "      redaktionelle Verantwortung liegt bei uns. Presseschauen, die ohne Einzelprüfung erschienen sind, etwa aus\n"
                 "      der Zeit vor dieser Umstellung, tragen weiterhin den Hinweis „KI-generierter Inhalt“.\n    </li>\n"),
        sub_once(r"    <li>\n      <strong>Social-Media-Posts:</strong>.*?</li>\n",
                 "    <li>\n      <strong>Social-Media-Posts:</strong> Beiträge auf Mastodon und Bluesky werden von Hand\n"
                 "      verfasst bzw. aus der geprüften Presseschau übernommen und von Hand veröffentlicht.\n    </li>\n"),
        ("    Alle KI-generierten Inhalte wurden aus öffentlich zugänglichen Quellen erstellt.\n"
         "    Die KI gibt keine Meinung der Redaktion wieder und ersetzt keine redaktionelle Prüfung.",
         "    Alle KI-gestützten Inhalte entstehen aus öffentlich zugänglichen Quellen. Automatisch erzeugte\n"
         "    Kurztexte, die ohne Prüfung erscheinen, geben nicht die Meinung der Redaktion wieder."),
    ])

    edit("app/templates/methodik.html", "Menschen veröffentlichen", [
        ("      <li><strong>KI wird gekennzeichnet.</strong> Texte, die ein Sprachmodell erzeugt hat, tragen einen entsprechenden Hinweis.</li>",
         "      <li><strong>Menschen veröffentlichen.</strong> Presseschau, Blogbeiträge und Posts in sozialen Netzwerken entstehen\n"
         "        als Entwurf und gehen erst online, wenn ein Mensch sie freigegeben hat. Was ohne Einzelprüfung erscheint, ist gekennzeichnet (siehe\n"
         "        <a href=\"#redaktion\">Redaktionelle Prüfung</a>).</li>"),
        ("\n    <h3>Bundestag im Vergleich</h3>",
         "\n    <p>Das Ergebnis ist ein <strong>Entwurf</strong>. Er erscheint erst, nachdem ihn ein Mensch mit den Quellen abgeglichen,\n"
         "      bei Bedarf korrigiert und freigegeben hat (siehe <a href=\"#redaktion\">Redaktionelle Prüfung</a>).</p>\n\n"
         "    <h3>Bundestag im Vergleich</h3>"),
        ("      <li>KI-erzeugte Texte sind als solche gekennzeichnet. Sprachmodelle machen Fehler. Maßgeblich ist immer der verlinkte\n"
         "        Originalbeitrag.</li>\n    </ul>\n  </section>\n",
         "      <li>Sprachmodelle machen Fehler. Maßgeblich ist immer der verlinkte Originalbeitrag.</li>\n    </ul>\n\n"
         "    <h3 id=\"redaktion\">Redaktionelle Prüfung</h3>\n"
         "    <p>Presseschau und Tagesbericht im Blog schreibt zunächst ein Sprachmodell als Entwurf. Veröffentlicht wird nichts\n"
         "      automatisch. Vor der Freigabe prüfen wir den Entwurf gegen die verlinkten Beiträge: Stimmen Zahlen, Namen und\n"
         "      Zuordnungen? Sind Umfeld-Medien nicht als Position der Partei dargestellt? Ist eine Zuspitzung im Kommentar durch\n"
         "      Tatsachen gedeckt? Was nicht stimmt, wird korrigiert oder gestrichen. Für die veröffentlichten Texte tragen wir\n"
         "      die redaktionelle Verantwortung.</p>\n"
         "    <p>Auch Posts auf Mastodon und Bluesky gehen nur von Hand raus und beruhen auf der freigegebenen Presseschau.\n"
         "      Presseschauen, die ohne Einzelprüfung erschienen sind, etwa aus der Zeit vor dieser Umstellung, tragen weiterhin\n"
         "      den Hinweis „KI-generierter Inhalt“.\n"
         "      Automatisch erzeugte Kurztexte, die ohne Prüfung erscheinen, etwa Beschreibungen von YouTube-Videos, bleiben\n"
         "      Hilfsmittel; maßgeblich ist der Originalbeitrag.</p>\n  </section>\n"),
        ("      <li><strong>KI:</strong> Zusammenfassungen können verkürzen, gewichten oder sich irren. Die Presseschau kennt nur eine\n"
         "        Auswahl der Beiträge im Wortlaut,",
         "      <li><strong>Zusammenfassungen:</strong> Auch eine geprüfte Presseschau verkürzt und gewichtet. Der Entwurf kennt nur eine\n"
         "        Auswahl der Beiträge im Wortlaut,"),
    ])

    # ── Jobs: kein automatischer Social-Post mehr ───────────────────────────────
    edit("deploy/jobs.conf", "# social_post", [
        ("social_post  | *-*-* 07:30        | auto | 15",
         "# social_post: abgeschaltet -- Posts gehen nur von Hand raus (/admin/redaktion/social)\n"
         "# social_post  | *-*-* 07:30        | auto | 15"),
        ("# Blog-Agent: Tagesbericht zum Vortag.",
         "# Blog-Agent: Tagesbericht zum Vortag, immer als Entwurf (Freigabe unter /admin/redaktion)."),
    ])

    # ── Tests an das neue Verhalten anpassen ────────────────────────────────────
    edit("tests/test_daily_blog.py", "immer nur Entwurf", [
        ('    assert dry["status"] == "published" and not list(tmp_path.iterdir())   # Trockenlauf schreibt nichts\n'
         '    res = B.run(db, DAY)\n'
         '    assert res["status"] == "published"\n'
         '    text = (tmp_path / f"{DAY}-afd-monitor-tagesbericht.md").read_text()\n'
         '    assert text.startswith("---\\ntitle: Tagesbericht 13.10.\\n") and "tags: [afd-monitor]" in text and "Art. 50" in text\n',
         '    assert dry["status"] == "draft" and not list(tmp_path.iterdir())   # Trockenlauf schreibt nichts\n'
         '    res = B.run(db, DAY)\n'
         '    assert res["status"] == "draft"                                    # immer nur Entwurf, auch mit BLOG_AUTO_PUBLISH\n'
         '    text = next(tmp_path.rglob(f"{DAY}-afd-monitor-tagesbericht.md")).read_text()\n'
         '    assert text.startswith("---\\ntitle: Tagesbericht 13.10.\\n") and "tags: [afd-monitor]" in text and "Art. 50" not in text\n'),
    ])

    edit("tests/test_summarize.py", "(als Entwurf)", [
        ("    assert db.query(m.DailySummary).count() == 1                      # was klappte, ist gespeichert",
         "    assert db.query(m.DailySummary).execution_options(entwuerfe=True).count() == 1   # was klappte, ist gespeichert (als Entwurf)"),
    ])



if __name__ == "__main__":
    try:
        plan()
    except Fehler as e:
        print(f"ABGEBROCHEN, nichts geaendert:\n  {e}")
        sys.exit(1)
    for line in REPORT:
        print(line)
    for path, text in CHANGES.items():
        Path(path).write_text(text, encoding="utf-8")
    old = Path("app/templates/admin_social_draft.html")
    if old.exists():
        old.unlink()
        print("app/templates/admin_social_draft.html: geloescht (ersetzt durch /admin/redaktion/social)")
    print("Fertig. Danach: alembic upgrade head (Migration 0024) und deploy/install-timers.sh")
