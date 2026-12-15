"""Oeffentliche Seiten /material (Flyer, Plakate und Bilder zum Herunterladen) und /unterstuetzen.

Die Dateien liegen unter app/static/material/, Vorschaubilder unter app/static/material/vorschau/.
Angezeigt wird nur, was dort wirklich liegt. Einbinden in main.py:
    from app import material as _material  # noqa: E402
    app.include_router(_material.init(templates))
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

router = APIRouter()
_templates: Optional[Jinja2Templates] = None

DIR = Path(__file__).resolve().parent / "static" / "material"
URL = "/static/material"


@dataclass(frozen=True)
class Item:
    titel: str
    text: str
    vorschau: str                      # Dateiname ohne Endung in vorschau/
    dateien: tuple                     # ((Beschriftung, Dateiname), ...)
    quer: bool = False                 # Vorschau im Querformat


GRUPPEN = [
    ("flyer", "Flyer", "Zum Verteilen am Infostand, in der Nachbarschaft, im Café oder im Verein.", [
        Item("Flyer A5", "Einseitig. Was der Monitor kann, mit QR-Code zur Startseite und zum Newsletter.",
             "flyer-a5", (("A5", "flyer-a5.pdf"), ("2 auf A4 zum Selbstdrucken", "flyer-a5-2fach-a4.pdf"))),
        Item("Flyer A6", "Vorder- und Rückseite. Klein genug für jede Tasche.",
             "flyer-a6", (("A6, 2 Seiten", "flyer-a6.pdf"), ("4 auf A4, beidseitig", "flyer-a6-4fach-a4.pdf"))),
    ]),
    ("plakate", "Plakate", "Für Schwarze Bretter in Uni, Schule, Stadtteilzentrum, Verein oder Betrieb.", [
        Item("Plakat mit Abreißzetteln", "DIN A4. Unten zum Abreißen: die Adresse zum Mitnehmen.",
             "plakat-a4", (("A4", "plakat-a4.pdf"),)),
        Item("Wir schauen hin.", "Was die AfD jeden Tag sagt, postet und beschließt – gesammelt und belegt.",
             "plakat-hinschauen-a4", (("A4", "plakat-hinschauen-a4.pdf"), ("A5", "plakat-hinschauen-a5.pdf"),
                                      ("A6", "plakat-hinschauen-a6.pdf"))),
        Item("Wer zahlt die AfD?", "Großspenden an die AfD, mit Name, Ort und Quelle – Hinweis auf /spenden.",
             "plakat-spenden-a4", (("A4", "plakat-spenden-a4.pdf"), ("A5", "plakat-spenden-a5.pdf"),
                                   ("A6", "plakat-spenden-a6.pdf"))),
        Item("Wer sitzt da für die AfD?", "Die AfD-Fraktionen im Bundestag und in den Landtagen – Hinweis auf /fraktionen.",
             "plakat-fraktionen-a4", (("A4", "plakat-fraktionen-a4.pdf"), ("A5", "plakat-fraktionen-a5.pdf"),
                                      ("A6", "plakat-fraktionen-a6.pdf"))),
    ]),
    ("bilder", "Bilder für soziale Medien", "Als Antwort unter Beiträge der AfD: „Hinschauen. Protokollieren. Widerstand.“", [
        Item("Quadratisch, hell", "1080 × 1080 Pixel, für Instagram, Mastodon und Bluesky.",
             "antwort-quadrat", (("Herunterladen", "antwort-quadrat.png"),)),
        Item("Quadratisch, dunkel", "1080 × 1080 Pixel.", "antwort-quadrat-dunkel", (("Herunterladen", "antwort-quadrat-dunkel.png"),)),
        Item("Querformat, hell", "1200 × 675 Pixel, für X, Bluesky und Threads.",
             "antwort-quer", (("Herunterladen", "antwort-quer.png"),), quer=True),
        Item("Querformat, dunkel", "1200 × 675 Pixel.", "antwort-quer-dunkel", (("Herunterladen", "antwort-quer-dunkel.png"),), quer=True),
    ]),
]


def groesse(n: int) -> str:
    """Dateigroesse lesbar, deutsch."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB".replace(".", ",")
    return f"{max(1, round(n / 1000))} KB"


def katalog(base: Path = DIR) -> list:
    """Gruppen mit den Eintraegen, deren Dateien vorhanden sind."""
    out = []
    for key, titel, text, items in GRUPPEN:
        eintraege = []
        for it in items:
            dateien = [{"label": lab, "url": f"{URL}/{fn}", "art": fn.rsplit(".", 1)[-1].upper(),
                        "groesse": groesse((base / fn).stat().st_size)}
                       for lab, fn in it.dateien if (base / fn).is_file()]
            if not dateien:
                continue
            v = base / "vorschau" / f"{it.vorschau}.webp"
            eintraege.append({"titel": it.titel, "text": it.text, "quer": it.quer, "dateien": dateien,
                              "vorschau": f"{URL}/vorschau/{it.vorschau}.webp" if v.is_file() else None})
        if eintraege:
            out.append({"key": key, "titel": titel, "text": text, "eintraege": eintraege})
    return out


TEASER = (("flyer", "flyer-a5", "Flyer"), ("plakate", "plakat-a4", "Plakate"), ("bilder", "antwort-quadrat", "Antwortbilder"))


def teaser(base: Path = DIR) -> list:
    """Drei Vorschaubilder fuer /unterstuetzen (nur vorhandene)."""
    return [{"key": k, "titel": t, "vorschau": f"{URL}/vorschau/{v}.webp"}
            for k, v, t in TEASER if (base / "vorschau" / f"{v}.webp").is_file()]


def init(templates: Jinja2Templates) -> APIRouter:
    global _templates
    _templates = templates
    return router


@router.get("/material", response_class=HTMLResponse)
def material(request: Request):
    return _templates.TemplateResponse(request, "material.html", {"gruppen": katalog()})


@router.get("/unterstuetzen", response_class=HTMLResponse)
def unterstuetzen(request: Request):
    donate = _templates.env.globals.get("donate_url", "")
    return _templates.TemplateResponse(request, "unterstuetzen.html", {"donate_url": donate, "material": teaser()})
