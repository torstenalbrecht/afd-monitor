import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import feedparser

from app.pipeline import faktencheck_matcher as F


class FakeDB:
    def __init__(self):
        self.rows, self.committed = [], False

    def execute(self, stmt, params=None):
        if params:
            self.rows.append(params)

    def commit(self):
        self.committed = True

    def get(self, model, key):
        return None

    def add(self, obj):
        self.added = obj
        self.all_added = getattr(self, "all_added", []) + [obj]

    def rollback(self):
        pass


def _feed(*items):
    body = "".join(f"<item><title>{t}</title><link>https://x.de/{i}</link><description>{d}</description></item>"
                   for i, (t, d) in enumerate(items))
    f = feedparser.parse(f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>')
    f["http_status"] = 200
    return f


def test_fallback_url_used_when_first_is_empty(monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        return _feed() if "index~rss2" in url else _feed(("Faktencheck: AfD behauptet X", "falsch"))
    monkeypatch.setattr(F, "_load_feed", fake)
    monkeypatch.setattr(F, "FAKTENCHECK_FEEDS", [("tagesschau", ["https://t/index~rss2.xml", "https://t/alt"], None)])
    db = FakeDB()
    assert F.collect_faktenchecks(db) == 1 and calls == ["https://t/index~rss2.xml", "https://t/alt"]
    assert db.rows[0]["quelle"] == "tagesschau" and db.committed
    assert db.added.key == F.LASTRUN_KEY                     # erfolgreicher Lauf wird fuer Health vermerkt


def test_no_run_mark_when_all_feeds_unreachable(monkeypatch):
    monkeypatch.setattr(F, "_load_feed", lambda url: _feed())
    monkeypatch.setattr(F, "FAKTENCHECK_FEEDS", [("correctiv", ["https://c/feed/"], None)])
    db = FakeDB()
    assert F.collect_faktenchecks(db) == 0
    keys = [o.key for o in db.all_added]
    assert F.LASTRUN_KEY not in keys                                    # kein "erfolgreicher Lauf"
    assert keys == [F.FEED_STATE_PREFIX + "correctiv"]                  # aber Zustand der Quelle fuer Health


def test_belltower_general_feed_needs_factcheck_wording(monkeypatch):
    monkeypatch.setattr(F, "_load_feed", lambda url: _feed(
        ("AfD-Parteitag: Die Bilder des Wochenendes", "Reportage"),
        ("Faktencheck: Was an der AfD-Behauptung zur Migration stimmt", "Desinformation geprüft")))
    monkeypatch.setattr(F, "FAKTENCHECK_FEEDS", [("belltower", ["https://b/feed/"], F.FAKT_TERMS)])
    db = FakeDB()
    assert F.collect_faktenchecks(db) == 1
    assert "Faktencheck" in db.rows[0]["titel"]


def test_configured_feeds_have_no_dead_belltower_category_url():
    urls = [u for _, urls, _ in F.FAKTENCHECK_FEEDS for u in urls]
    assert not any("category/faktencheck" in u for u in urls)


def test_discover_feed_urls():
    html = """<head><link rel="stylesheet" href="/a.css">
      <link rel="alternate" type="application/rss+xml" title="Faktencheck" href="/faktencheck/feed/?x=1&amp;y=2">
      <link type="application/atom+xml" rel='alternate' href='https://ex.de/atom.xml'>
      <link rel="alternate" hreflang="en" href="https://ex.de/en/"></head>"""
    assert F.discover_feed_urls(html, "https://ex.de/start") == ["https://ex.de/faktencheck/feed/?x=1&y=2", "https://ex.de/atom.xml"]


def test_load_feed_falls_back_to_discovered_feed(monkeypatch):
    import httpx
    rss = '<?xml version="1.0"?><rss version="2.0"><channel><title>x</title><item><title>Faktencheck AfD</title><link>https://ex.de/1</link></item></channel></rss>'
    pages = {"https://ex.de/": ("text/html; charset=utf-8", '<link rel="alternate" type="application/rss+xml" href="/feed/">'),
             "https://ex.de/feed/": ("application/rss+xml", rss)}

    def fake_get(url):
        ct, body = pages[url]
        return httpx.Response(200, headers={"content-type": ct}, text=body, request=httpx.Request("GET", url))
    monkeypatch.setattr(F, "_get", fake_get)
    feed = F._load_feed("https://ex.de/")
    assert len(feed.entries) == 1 and feed["discovered"] == "https://ex.de/feed/"


def test_new_sources_configured_and_unique():
    names = [q for q, _, _ in F.FAKTENCHECK_FEEDS]
    assert len(names) == len(set(names)) >= 7
    assert {"zdfheute", "dw", "volksverpetzer"} <= set(names)
    assert not {"dpa", "afp", "br24", "gadmo"} & set(names)                 # am 06.11.2026 entfernt
    # breite Nachrichten-Feeds nur mit Pflicht-Stichworten, sonst landet jede DW-/ZDF-Meldung mit AfD-Bezug drin
    filt = {q: m for q, _, m in F.FAKTENCHECK_FEEDS}
    assert filt["dw"] and filt["zdfheute"]
