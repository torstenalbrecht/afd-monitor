"""Einmal ausfuehren (im Projektordner): python3 scripts/patch_material.py
1. app/main.py: alte /unterstuetzen-Route entfernen (steht jetzt in app/material.py), Spendenlink fuer alle
   Vorlagen freigeben, Router fuer /material und /unterstuetzen einbinden, /material in robots.txt
2. app/seo.py: /material in die Sitemap
3. app/templates/index.html: Kasten „Den Monitor unterstützen“ unten auf der Startseite
Das Skript laesst sich gefahrlos mehrmals ausfuehren. Danach kann es geloescht werden."""
import re
from pathlib import Path


def patch(path, fn):
    p = Path(path)
    s = p.read_text(encoding="utf-8")
    t, msg = fn(s)
    if t != s:
        p.write_text(t, encoding="utf-8")
    print(f"{path}: {msg}")


def main_py(s):
    if "_material.init(templates)" in s:
        return s, "schon umgestellt"
    route = re.compile(r'\n@app\.get\("/unterstuetzen", response_class=HTMLResponse\)\ndef unterstuetzen\(request: Request\):\n'
                       r'(?:    .*\n)+?    return templates\.TemplateResponse\(request, "unterstuetzen\.html".*\n')
    assert len(route.findall(s)) == 1, "/unterstuetzen-Route nicht eindeutig gefunden -- abgebrochen, nichts geaendert"
    s = route.sub("\n", s, count=1)
    m = re.search(r'^DONATE_URL = .*$', s, re.M)
    assert m, "DONATE_URL nicht gefunden -- abgebrochen"
    s = s[:m.end()] + '\ntemplates.env.globals["donate_url"] = DONATE_URL' + s[m.end():]
    anchor = "app.include_router(_security_txt.router)\n"
    assert anchor in s, "security_txt-Router nicht gefunden -- abgebrochen"
    s = s.replace(anchor, anchor + "from app import material as _material  # noqa: E402\n"
                                   "app.include_router(_material.init(templates))\n", 1)
    robots = '"Allow: /unterstuetzen\\n"\n'
    if robots in s and "Allow: /material" not in s:
        s = s.replace(robots, robots + '        "Allow: /material\\n"\n', 1)
    return s, "Route /unterstuetzen nach app/material.py verschoben, /material eingebunden"


def seo_py(s):
    if '"/material"' in s:
        return s, "schon umgestellt"
    a = '("/unterstuetzen", None),'
    assert a in s, "Eintrag /unterstuetzen nicht gefunden"
    return s.replace(a, a + ' ("/material", None),', 1), "/material in der Sitemap"


def index_html(s):
    if "support_box.html" in s:
        return s, "schon umgestellt"
    a = '<section class="home-bottom">\n'
    assert a in s, "home-bottom nicht gefunden"
    s = s.replace(a, a + '  {% set sb_id = "home" %}{% include "partials/support_box.html" %}\n', 1)
    return s, "Unterstützen-Kasten auf der Startseite"


patch("app/main.py", main_py)
patch("app/seo.py", seo_py)
patch("app/templates/index.html", index_html)
