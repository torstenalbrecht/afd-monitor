"""Grossspenden: Seite von bundestag.de einlesen, Strasse verwerfen."""
from app import spenden as S

PAGE = """<table><tr><th>Partei</th><th>Spende</th><th>Spender</th><th>Eingang der Spende</th><th>Eingang der Anzeige, Drucksache</th></tr>
<tr><td>AfD</td><td>50.000,00 Euro</td><td>Prof. Dr. Max Muster<br>Musterweg 12<br>23627 Groß Grönau</td>
<td>09.12.2025</td><td>29.12.2025<br><a href="https://dserver.bundestag.de/btd/21/040/2104050.pdf">Drs. 21/4050</a></td></tr>
<tr><td>CSU</td><td>136.000 Euro</td><td>Verband X e.V.<br>Hauptstr. 1<br>80333 München</td><td>23.12.2025</td><td>26.12.2025</td></tr>
<tr><td>Alternative für Deutschland</td><td>2.349.906,62 Euro</td><td>Erika Beispiel<br>Dorfstraße 3<br>A-6820 Frastanz<br>Österreich</td>
<td>01.02.2025</td><td>03.02.2025 Drs. 21/100</td></tr>
<tr><td>AfD</td><td>80.000 Euro</td><td>Beispiel Holding GmbH<br>c/o Kanzlei Y<br>Ring 5<br>10115 Berlin</td><td>02.03.2025</td><td>04.03.2025</td></tr>
</table>"""


def test_seite_einlesen():
    rows = S.parse_page(PAGE, 2025, "https://x")
    assert [r["spender"] for r in rows] == ["Prof. Dr. Max Muster", "Erika Beispiel", "Beispiel Holding GmbH"]
    a, b, c = rows
    assert a["betrag"] == 50000.0 and a["ort"] == "Groß Grönau" and a["datum_spende"] == "2025-12-09"
    assert a["drucksache"] == "21/4050" and a["drucksache_url"].endswith("2104050.pdf") and a["art"] == "Privatperson"
    assert b["betrag"] == 2349906.62 and b["ort"] == "Frastanz" and b["land"] == "Österreich"
    assert c["art"] == "Organisation" and c["ort"] == "Berlin"
    assert all("weg" not in str(r).lower() and "straße" not in str(r).lower() and "ring 5" not in str(r).lower()
               for r in rows)


def test_betrag_und_schluessel():
    assert S.euro(2349906.62) == "2.349.906,62 €" and S.euro(50000) == "50.000 €"
    assert S.parse_amount("999.990 Euro") == 999990.0
    r = S.parse_page(PAGE, 2025, "u")[0]
    assert S.key(r) == "2025|prof. dr. max muster|50000.00|2025-12-09"
