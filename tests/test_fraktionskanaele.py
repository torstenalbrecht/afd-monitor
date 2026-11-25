"""Kanäle der Fraktionen: Links erkennen, zusammenführen, einspielen."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("fk", Path(__file__).parents[1] / "scripts" / "fraktionskanaele.py")
K = importlib.util.module_from_spec(spec); spec.loader.exec_module(K)

HTML = """<a href="https://t.me/AfDLandtagBayern">TG</a><a href="https://twitter.com/AfD_Bayern_LT?ref=x">X</a>
<a href="https://twitter.com/intent/tweet?text=a">teilen</a><a href="https://www.facebook.com/sharer/sharer.php?u=1">fb</a>
<a href="https://www.instagram.com/afdfraktionbb/">IG</a><a href="https://www.youtube.com/@AfDFraktionBrandenburg">YT</a>
<a href="/impressum">Impressum</a><a href="https://andere.de/kontakt">fremd</a><a href="https://www.tiktok.com/@afd.fraktion">TT</a>"""


def test_classify_und_socials():
    assert K.classify("https://t.me/joinchat/abc") is None
    assert K.classify("https://x.com/i/flow/login") is None
    s = K.socials(HTML, "https://www.afd-landtag.bayern/")
    assert s["telegram"] == ["https://t.me/AfDLandtagBayern"] and s["x"] == ["https://x.com/AfD_Bayern_LT"]
    assert "facebook" not in s and s["tiktok"] == ["https://www.tiktok.com/@afd.fraktion"]
    assert s["youtube"] == ["https://www.youtube.com/@AfDFraktionBrandenburg"]
    assert K.subpages(HTML, "https://www.afd-landtag.bayern/") == ["https://www.afd-landtag.bayern/impressum"]


def test_merge_bestaetigt_und_ergaenzt():
    rows = [{"fraktion": "Landtag Bayern", "plattform": "telegram", "url": "https://t.me/AfDLandtagBayern",
             "quelle": "WhatsApp", "uebernehmen": "prüfen"}]
    K.merge(rows, {"telegram": ["https://t.me/AfDLandtagBayern"], "x": ["https://x.com/a", "https://x.com/b"]},
            "Landtag Bayern", "Startseite der Fraktion")
    assert len(rows) == 3 and rows[0]["uebernehmen"] == "ja" and "Startseite" in rows[0]["quelle"]
    assert [r["uebernehmen"] for r in rows[1:]] == ["ja", "prüfen"]


def test_to_state():
    rows = [{"fraktion": "Bundestag", "plattform": "webseite", "url": "https://www.afdbundestag.de/", "uebernehmen": "ja"},
            {"fraktion": "Bundestag", "plattform": "x", "url": "https://x.com/x", "uebernehmen": "nein"},
            {"fraktion": "Bundestag", "plattform": "mastodon", "url": "https://m/x", "uebernehmen": "ja"}]
    assert K.to_state(rows) == {"Bundestag": {"webseite": ["https://www.afdbundestag.de/"]}}
