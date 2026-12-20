"""Kein oeffentlicher Blog mehr: /blog, Blog-RSS und Blog-OG-Bilder fallen weg, Berichte nur noch im Admin.

    python scripts/patch_ohne_blog.py           # im Repo-Wurzelverzeichnis; aendert app/main.py, loescht blog_list.html

Alte Links leiten weiter: /blog -> /, Tages-/Wochenbericht/Satire -> /summaries/<datum>, sonstige Beitraege
-> /in-eigener-sache; der Feed antwortet 410.
Laeuft nur, wenn alle Stellen exakt passen (sonst bleibt alles unveraendert). Ein zweiter Lauf meldet "schon erledigt".
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "app" / "main.py"
BLOG_LIST = ROOT / "app" / "templates" / "blog_list.html"

OG_BLOG = '''@app.get("/og/blog/{slug}.png")
def og_blog(slug: str):
    from app import og
    from app.blog import store
    db = get_db()
    try:
        p = store.by_slug(db, slug)
    finally:
        db.close()
    if not p:
        raise HTTPException(404)
    return _png(og.render(p.title, f"Blog · {store.KIND_LABEL.get(p.kind, 'Beitrag')} · {p.day:%d.%m.%Y}"))


'''

BLOG_START = "# ── Blog (afd-monitor.de/blog) ──"
BLOG_END = '@app.get("/admin/blog", response_class=HTMLResponse)\n'

BLOG_NEU = '''# ── Blog: oeffentlich abgeschaltet ───────────────────────────────────────────
# Berichte (Tages-, Wochenbericht, Satire) gibt es nur noch im Admin (/admin/redaktion) und per Newsletter.
# Alte Links laufen nicht ins Leere: Berichte zeigen auf die Presseschau desselben Tages, Stellungnahmen auf
# /in-eigener-sache.

@app.get("/blog")
def blog_index():
    return RedirectResponse("/", status_code=301)


@app.get("/blog/feed.xml")
def blog_feed():
    return PlainTextResponse("Den Blog des AfD-Monitors gibt es nicht mehr. Presseschau als Feed: /feed/presseschau.rss\\n",
                             status_code=410)


@app.get("/blog/{slug}")
def blog_post(slug: str):
    m = re.fullmatch(r"(\\d{4}-\\d{2}-\\d{2})-afd-monitor-(?:tagesbericht|wochenbericht|satire)", slug)
    return RedirectResponse(f"/summaries/{m.group(1)}" if m else "/in-eigener-sache", status_code=301)


'''

NL_ALT = '''    url = f"{SITE}/blog/{post.slug}"
    if format == "txt":'''
NL_NEU = '''    url = f"{SITE}/"          # Berichte sind nicht oeffentlich: Link auf die Startseite
    if format == "txt":'''


def plan(src: str) -> str:
    if OG_BLOG in src or BLOG_START in src:
        assert src.count(OG_BLOG) == 1, "og_blog-Block nicht eindeutig gefunden"
        src = src.replace(OG_BLOG, "")
        assert src.count(BLOG_START) == 1, "Blog-Abschnitt nicht gefunden"
        a = src.index(BLOG_START)
        b = src.index(BLOG_END, a)
        block = src[a:b]
        for name in ("def blog_index(", "def blog_feed(", "def blog_post("):
            assert block.count(name) == 1, f"{name} nicht im Blog-Abschnitt"
        src = src[:a] + BLOG_NEU + src[b:]
    if NL_ALT in src:
        assert src.count(NL_ALT) == 1, "Newsletter-URL nicht eindeutig"
        src = src.replace(NL_ALT, NL_NEU)
    assert "blog_list.html" not in src, "blog_list.html wird noch verwendet"
    assert "/og/blog/" not in src
    return src


def main() -> int:
    src = MAIN.read_text(encoding="utf-8")
    neu = plan(src)
    if neu == src and not BLOG_LIST.exists():
        print("schon erledigt")
        return 0
    compile(neu, str(MAIN), "exec")
    if neu != src:
        MAIN.write_text(neu, encoding="utf-8")
        print("app/main.py angepasst")
    if BLOG_LIST.exists():
        BLOG_LIST.unlink()
        print("app/templates/blog_list.html geloescht")
    return 0


if __name__ == "__main__":
    sys.exit(main())
