"""Startseite: Stoppwoerter in "Themen heute"."""
from app.home import KEYWORD_STOP, topic_keywords


def test_stoppwoerter_fliegen_raus():
    rows = [("afd", 543), ("nazi", 138), ("presse", 129), ("medien", 129),
            ("weidel", 74), ("Niedersachsen", 30), ("remigration", 12)]
    assert [k["kw"] for k in topic_keywords(rows)] == ["nazi", "weidel", "remigration"]


def test_limit_und_leere_eintraege():
    rows = [("", 9), (None, 8)] + [(f"thema{i}", 10 - i) for i in range(10)]
    out = topic_keywords(rows, limit=4)
    assert len(out) == 4 and out[0] == {"kw": "thema0", "n": 10}


def test_suchbegriffe_sind_stoppwoerter():
    assert {"afd", "alternative fuer deutschland", "presse", "medien", "bundestag"} <= KEYWORD_STOP
