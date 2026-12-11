"""Statistik-Bild fuer den Social-Post: Daten, Alternativtext, PNG."""
from datetime import date, timedelta

from app import social_card as C

TODAY = date(2026, 12, 11)


def _stats(days=35):
    labels = [(TODAY - timedelta(days=i)).isoformat() for i in range(days, -1, -1)]
    series = {"Telegram": [10] * len(labels), "Presse": [5] * len(labels), "X": [0] * len(labels)}
    series["Telegram"][-2] = 40                                  # gestern
    return {"timeline": {"labels": labels, "series": series}, "overview": {"channels": 222},
            "faktenchecks": {"total": 57}}


def test_card_data_nimmt_30_volle_tage():
    c = C.card_data(_stats(), TODAY)
    assert len(c["bars"]) == 30 and c["bars"][-1]["day"] == TODAY - timedelta(days=1)   # heute nicht dabei
    assert c["groups"] == ["Presse", "Telegram"]                 # Gruppen ohne Werte fallen weg, Reihenfolge fest
    assert c["yesterday"] == 45 and c["sum"] == 29 * 15 + 45


def test_alt_text_deutsch():
    a = C.alt_text(C.card_data(_stats(), TODAY))
    assert "11. Dezember 2026" in a and "10. Dezember 2026" in a and "Telegram" in a and "222" in a


def test_render_png():
    png = C.render(C.card_data(_stats(), TODAY))
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image
    import io
    assert Image.open(io.BytesIO(png)).size == (1200, 675)
