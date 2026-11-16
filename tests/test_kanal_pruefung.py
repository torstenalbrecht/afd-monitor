"""Kanal-Pruefung: Handles, Feeds, Vorschlaege, Entscheidungen."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "kanal_pruefung", Path(__file__).resolve().parent.parent / "scripts" / "kanal_pruefung.py")
K = importlib.util.module_from_spec(spec); spec.loader.exec_module(K)


def test_handles_und_feeds():
    assert K.norm("https://t.me/s/Kanal_X/") == "kanal_x" and K.norm("@Kanal") == "kanal"
    assert K.feed_user("http://rss-bridge/?action=display&bridge=TikTok&username=max&format=Atom") == ("tiktok", "max")
    assert K.feed_user("https://nitter.example/MaxMuster/rss") == ("x", "maxmuster")
    assert K.feed_user("https://example.org/feed.xml") == ("", "")


def base(**kw):
    r = {"person": "", "kategorie": "partei", "kanal": "irgendwer", "beitraege_30t": 5, "weitergeleitet_anzahl": 0}
    r.update(kw)
    return r


def test_vorschlaege():
    assert K.vorschlag(base(person="Max Muster")) == "ok"
    assert K.vorschlag(base(person="Max Muster", kategorie="umfeld")) == "Kategorie auf partei setzen"
    assert K.vorschlag(base(kanal="AfD_Kreis_Musterstadt", kategorie="umfeld")) == "partei? (Name deutet auf AfD)"
    assert K.vorschlag(base(kategorie="umfeld")) == "umfeld prüfen"
    assert K.vorschlag(base(beitraege_30t=0, weitergeleitet_anzahl=1)) == "deaktivieren? (still und kaum weitergeleitet)"
    assert K.vorschlag(base(beitraege_30t=12)) == "PRÜFEN: kein AfD-Bezug erkennbar"


def test_entscheidungen_lesen(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("art;kanal;entscheidung\ntelegram;a;Umfeld\ntelegram;b;\nrss;c;deaktivieren\n", encoding="utf-8-sig")
    assert K.read_decisions(p) == [("telegram", "a", "umfeld"), ("rss", "c", "deaktivieren")]
    p.write_text("art;kanal;entscheidung\ntelegram;a;löschen\n", encoding="utf-8-sig")
    with pytest.raises(SystemExit):
        K.read_decisions(p)
