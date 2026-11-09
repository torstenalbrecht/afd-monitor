"""Erzeugt die Sprecherfiguren des Presseschau-Videos. Welche im Video erscheint, wird unter /admin/video gewaehlt.

  lupe    Die Lupe aus dem AfD-Monitor-Logo als Figur: Gesicht im Glas, Griff nach rechts unten wie im Logo.
  person  Gezeichnete Sprecherfigur mit Brille und Jackett.
  silhouette  Dunkle Kontur vor dem Regenbogen, nur der Mund bewegt sich.

Alles eigene Zeichnungen, keiner realen Person und keiner bekannten Figur nachgebildet.

Ausgabe je Figur: src/<figur>/*.svg (Ebenen) und frames/<figur>/avatar_<Mundform>_<open|closed>.png
(1000x1000, transparent). Neu bauen nach Aenderungen:  python3 app/video/assets/build_avatar.py   (braucht rsvg-convert)
Mundformen A-H und X entsprechen Rhubarb Lip Sync.

Ebenen (alle viewBox 0 0 1000 1000): base.svg, eyes_open.svg / eyes_closed.svg, mouth_<A..H,X>.svg und
overlay.svg (liegt ueber allem: Spiegelung auf dem Glas bzw. Brille).
Neue Figur: Eintrag in FIGURES ergaenzen und in app/video/render.py unter AVATARS benennen.
"""
import pathlib
import subprocess

OUT = pathlib.Path(__file__).resolve().parent
SRC = OUT / "src"
FRAMES = OUT / "frames"


def svg(body: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000" '
        'width="1000" height="1000">' + body + "</svg>"
    )


def mouth_shapes(C: dict) -> dict:
    """Mundformen nach Rhubarb, gezeichnet um (500, 555)."""
    L = C["line"]

    def open_mouth(top, bottom, half_w, teeth_h=0, tongue=None):
        x0, x1 = 500 - half_w, 500 + half_w
        shape = (f"M{x0} {top+4} Q500 {top-4} {x1} {top+4} "
                 f"Q{x1-4} {bottom-4} 500 {bottom} Q{x0+4} {bottom-4} {x0} {top+4} Z")
        out = f'<clipPath id="m"><path d="{shape}"/></clipPath>'
        out += f'<path d="{shape}" fill="{C["mouth"]}"/>'
        inner = ""
        if tongue:
            cy, rx, ry = tongue
            inner += f'<ellipse cx="500" cy="{cy}" rx="{rx}" ry="{ry}" fill="{C["tongue"]}"/>'
        if teeth_h:
            inner += f'<rect x="{x0}" y="{top-10}" width="{2*half_w}" height="{teeth_h+10}" fill="{C["teeth"]}"/>'
        out += f'<g clip-path="url(#m)">{inner}</g>'
        out += f'<path d="{shape}" fill="none" stroke="{L}" stroke-width="5" stroke-linejoin="round"/>'
        return out

    return {
        # X: Ruhe, leichtes Laecheln
        "X": f'<path d="M470 552 Q500 566 530 552" stroke="{L}" stroke-width="6" fill="none" stroke-linecap="round"/>',
        # A: geschlossen, Lippen aufeinander (P, B, M)
        "A": f'<path d="M466 553 L534 553" stroke="{L}" stroke-width="7" stroke-linecap="round"/>'
             f'<path d="M478 563 Q500 568 522 563" stroke="{C["lip"]}" stroke-width="5" fill="none" stroke-linecap="round"/>',
        # B: leicht offen, Zaehne zusammen (K, S, T, EE)
        "B": open_mouth(543, 568, 34, teeth_h=12),
        # C: offen (EH, AE)
        "C": open_mouth(538, 585, 37, teeth_h=11, tongue=(582, 22, 10)),
        # D: weit offen (AA)
        "D": open_mouth(534, 604, 44, teeth_h=11, tongue=(600, 26, 14)),
        # E: leicht gerundet (AO, ER)
        "E": open_mouth(538, 584, 26, teeth_h=8, tongue=(582, 16, 9)),
        # F: gespitzt (UW, OW, W)
        "F": f'<ellipse cx="500" cy="557" rx="13" ry="15" fill="{C["mouth"]}" stroke="{C["lip"]}" stroke-width="9"/>'
             f'<ellipse cx="500" cy="557" rx="20" ry="22" fill="none" stroke="{L}" stroke-width="3"/>',
        # G: F/V, obere Zaehne auf der Unterlippe
        "G": open_mouth(543, 566, 32, teeth_h=16)
             + f'<path d="M474 566 Q500 574 526 566" stroke="{C["lip"]}" stroke-width="6" fill="none" stroke-linecap="round"/>',
        # H: L, Zunge hinter den Zaehnen
        "H": open_mouth(538, 586, 36, teeth_h=8, tongue=(552, 20, 13)),
    }


# ══ Figur "lupe" ══════════════════════════════════════════════════════════════════════════
CL = dict(
    rim="#1F3B5C", rim_hi="#2E5682", rim_dark="#162B44",      # Fassung: Navy wie im Video
    glass="#F4F8FC", glass_edge="#D5E3F1",                    # Glas: helles Blau-Weiss
    handle="#1F3B5C", grip="#F2B33D", grip_dark="#C98F22",     # Griff mit Akzent-Gelb
    line="#1B1B22", mouth="#6E2A2E", tongue="#D8656B", teeth="#FFFFFF", lip="#B8625E",
    eye_white="#FFFFFF", cheek="#E77F7A",
)

# Mittelpunkt und Radius des Glases; Gesicht und Mund richten sich danach
CX, CY, R = 470, 420, 300
RIM = 46


LUPE_BASE = f"""
<!-- Griff (unter der Fassung), schraeg nach rechts unten wie im Logo -->
<g transform="rotate(-45 {CX} {CY})">
  <rect x="{CX - 34}" y="{CY + R + 10}" width="68" height="80" rx="10" fill="{CL['rim_dark']}"/>
  <rect x="{CX - 46}" y="{CY + R + 80}" width="92" height="250" rx="46" fill="{CL['grip']}"/>
  <rect x="{CX - 46}" y="{CY + R + 150}" width="92" height="12" fill="{CL['grip_dark']}" opacity="0.5"/>
  <rect x="{CX - 46}" y="{CY + R + 200}" width="92" height="12" fill="{CL['grip_dark']}" opacity="0.5"/>
  <rect x="{CX - 46}" y="{CY + R + 250}" width="92" height="12" fill="{CL['grip_dark']}" opacity="0.5"/>
</g>
<!-- Glas -->
<circle cx="{CX}" cy="{CY}" r="{R}" fill="{CL['glass']}"/>
<circle cx="{CX}" cy="{CY}" r="{R - 18}" fill="none" stroke="{CL['glass_edge']}" stroke-width="22"/>
<!-- Fassung -->
<circle cx="{CX}" cy="{CY}" r="{R}" fill="none" stroke="{CL['rim']}" stroke-width="{RIM}"/>
<path d="M{CX - R * 0.80:.0f} {CY - R * 0.62:.0f} A{R} {R} 0 0 1 {CX + R * 0.30:.0f} {CY - R * 0.95:.0f}"
      stroke="{CL['rim_hi']}" stroke-width="12" fill="none" stroke-linecap="round"/>
<!-- Wangen -->
<ellipse cx="{CX - 150}" cy="{CY + 95}" rx="42" ry="24" fill="{CL['cheek']}" opacity="0.30"/>
<ellipse cx="{CX + 150}" cy="{CY + 95}" rx="42" ry="24" fill="{CL['cheek']}" opacity="0.30"/>
<!-- Augenbrauen -->
<path d="M{CX - 150} {CY - 105} Q{CX - 100} {CY - 130} {CX - 50} {CY - 108}" stroke="{CL['line']}" stroke-width="13"
      fill="none" stroke-linecap="round"/>
<path d="M{CX + 50} {CY - 108} Q{CX + 100} {CY - 130} {CX + 150} {CY - 105}" stroke="{CL['line']}" stroke-width="13"
      fill="none" stroke-linecap="round"/>
"""

# Spiegelung auf dem Glas -- liegt ueber Augen und Mund
LUPE_OVERLAY = f"""
<path d="M{CX - 210} {CY - 70} Q{CX - 200} {CY - 190} {CX - 90} {CY - 225}" stroke="#FFFFFF" stroke-opacity="0.85"
      stroke-width="20" fill="none" stroke-linecap="round"/>
<circle cx="{CX - 225}" cy="{CY - 15}" r="11" fill="#FFFFFF" fill-opacity="0.85"/>
"""

EX, EY = 100, CY - 40       # Augen: Abstand von der Mitte, Hoehe
LUPE_EYES = {
    "open": f"""
<ellipse cx="{CX - EX}" cy="{EY}" rx="42" ry="50" fill="{CL['eye_white']}" stroke="{CL['line']}" stroke-width="6"/>
<ellipse cx="{CX + EX}" cy="{EY}" rx="42" ry="50" fill="{CL['eye_white']}" stroke="{CL['line']}" stroke-width="6"/>
<circle cx="{CX - EX + 6}" cy="{EY + 6}" r="21" fill="{CL['line']}"/>
<circle cx="{CX + EX + 6}" cy="{EY + 6}" r="21" fill="{CL['line']}"/>
<circle cx="{CX - EX + 13}" cy="{EY - 2}" r="7" fill="#FFFFFF"/>
<circle cx="{CX + EX + 13}" cy="{EY - 2}" r="7" fill="#FFFFFF"/>
""",
    "closed": f"""
<path d="M{CX - EX - 36} {EY + 4} Q{CX - EX} {EY + 26} {CX - EX + 36} {EY + 4}" stroke="{CL['line']}" stroke-width="8"
      fill="none" stroke-linecap="round"/>
<path d="M{CX + EX - 36} {EY + 4} Q{CX + EX} {EY + 26} {CX + EX + 36} {EY + 4}" stroke="{CL['line']}" stroke-width="8"
      fill="none" stroke-linecap="round"/>
""",
}

# Mund im Glas bei (CX, CY + 125), 1,7-mal groesser als gezeichnet
LUPE_MOUTHS = {k: f'<g transform="translate({CX} {CY + 125}) scale(1.7) translate(-500 -555)">{v}</g>'
               for k, v in mouth_shapes(CL).items()}


# ══ Figur "person" ════════════════════════════════════════════════════════════════════════

CP = dict(
    skin="#E3A782", skin_shade="#C98B66", cheek="#E77F7A",
    hair="#2B2F4A", hair_hi="#3C4266",
    jacket="#1F3B5C", jacket_hi="#2A4C74", shirt="#F2EEE6",
    line="#3A2422", mouth="#6E2A2E", tongue="#D8656B", teeth="#FFFFFF",
    lip="#B8625E", glass="#1E1E28", accent="#F2B33D",
)

PERSON_BASE = f"""
<!-- Hals -->
<path d="M458 590 L542 590 L546 735 L454 735 Z" fill="{CP['skin_shade']}"/>
<!-- Oberkoerper -->
<path d="M200 1000 C205 830 300 745 425 718 L500 770 L575 718 C700 745 795 830 800 1000 Z" fill="{CP['jacket']}"/>
<path d="M425 718 L500 770 L470 870 L395 740 Z" fill="{CP['jacket_hi']}"/>
<path d="M575 718 L500 770 L530 870 L605 740 Z" fill="{CP['jacket_hi']}"/>
<path d="M432 712 L500 795 L568 712 L548 704 L500 760 L452 704 Z" fill="{CP['shirt']}"/>
<path d="M452 704 L500 760 L548 704 Z" fill="{CP['skin_shade']}"/>
<!-- Ansteckmikrofon -->
<rect x="606" y="812" width="16" height="30" rx="8" fill="#15151c"/>
<rect x="611" y="840" width="6" height="16" fill="#15151c"/>
<!-- Anstecker -->
<circle cx="395" cy="830" r="12" fill="{CP['accent']}"/>
<!-- Haare hinten -->
<path d="M318 470 C290 270 400 178 505 178 C620 178 712 265 684 470 C680 540 662 572 640 572 C620 572 612 555 612 540 L388 540 C388 555 380 572 360 572 C338 572 320 540 318 470 Z" fill="{CP['hair']}"/>
<!-- Ohren -->
<ellipse cx="338" cy="455" rx="24" ry="40" fill="{CP['skin_shade']}"/>
<ellipse cx="662" cy="455" rx="24" ry="40" fill="{CP['skin_shade']}"/>
<!-- Gesicht -->
<path d="M342 400 C342 288 412 232 500 232 C588 232 658 288 658 400 L658 455 C658 560 590 640 500 640 C410 640 342 560 342 455 Z" fill="{CP['skin']}"/>
<!-- Wangen -->
<ellipse cx="405" cy="520" rx="34" ry="20" fill="{CP['cheek']}" opacity="0.28"/>
<ellipse cx="595" cy="520" rx="34" ry="20" fill="{CP['cheek']}" opacity="0.28"/>
<!-- Pony -->
<path d="M332 405 C318 270 410 200 515 200 C620 200 690 275 668 405 C650 345 615 300 560 292 C590 318 600 340 602 352 C540 318 470 300 410 312 C380 330 350 365 332 405 Z" fill="{CP['hair']}"/>
<path d="M420 236 C470 214 545 214 590 236 C548 228 470 230 420 236 Z" fill="{CP['hair_hi']}"/>
<!-- Augenbrauen -->
<path d="M405 372 Q440 356 475 370" stroke="{CP['hair']}" stroke-width="10" fill="none" stroke-linecap="round"/>
<path d="M525 370 Q560 356 595 372" stroke="{CP['hair']}" stroke-width="10" fill="none" stroke-linecap="round"/>
<!-- Nase -->
<path d="M503 452 Q486 495 500 505 Q510 508 518 502" stroke="{CP['skin_shade']}" stroke-width="7" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
"""

PERSON_OVERLAY = f"""
<circle cx="440" cy="435" r="50" fill="#ffffff" fill-opacity="0.12" stroke="{CP['glass']}" stroke-width="7"/>
<circle cx="560" cy="435" r="50" fill="#ffffff" fill-opacity="0.12" stroke="{CP['glass']}" stroke-width="7"/>
<path d="M488 428 Q500 418 512 428" stroke="{CP['glass']}" stroke-width="7" fill="none"/>
<path d="M390 430 L345 420" stroke="{CP['glass']}" stroke-width="7" stroke-linecap="round"/>
<path d="M610 430 L655 420" stroke="{CP['glass']}" stroke-width="7" stroke-linecap="round"/>
<path d="M412 410 Q425 398 440 396" stroke="#ffffff" stroke-opacity="0.6" stroke-width="5" fill="none" stroke-linecap="round"/>
<path d="M532 410 Q545 398 560 396" stroke="#ffffff" stroke-opacity="0.6" stroke-width="5" fill="none" stroke-linecap="round"/>
"""

PERSON_EYES = {
    "open": f"""
<ellipse cx="440" cy="438" rx="12" ry="15" fill="{CP['line']}"/>
<ellipse cx="560" cy="438" rx="12" ry="15" fill="{CP['line']}"/>
<circle cx="445" cy="432" r="4" fill="#fff"/>
<circle cx="565" cy="432" r="4" fill="#fff"/>
""",
    "closed": f"""
<path d="M426 440 Q440 450 454 440" stroke="{CP['line']}" stroke-width="6" fill="none" stroke-linecap="round"/>
<path d="M546 440 Q560 450 574 440" stroke="{CP['line']}" stroke-width="6" fill="none" stroke-linecap="round"/>
""",
}

PERSON_MOUTHS = mouth_shapes(CP)


# ══ Figur "silhouette" ════════════════════════════════════════════════════════════════════
# Dunkle Kontur vor dem Regenbogen; nur der Mund bewegt sich (keine Augen, kein Blinzeln).

CS = dict(
    body="#1B1B22", line="#EDE6DA", mouth="#4A1A1E", tongue="#D8656B", teeth="#FFFFFF", lip="#EDE6DA",
)
RAINBOW = ["#E40303", "#FF8C00", "#FFED00", "#008026", "#004DFF", "#750787"]
_RB_TOP, _RB_H = 170, 600                      # Regenbogen-Scheibe hinter dem Kopf

SILHOUETTE_BASE = (
    f'<clipPath id="rb"><circle cx="500" cy="{_RB_TOP + _RB_H // 2}" r="{_RB_H // 2}"/></clipPath>'
    '<g clip-path="url(#rb)">'
    + "".join(f'<rect x="200" y="{_RB_TOP + i * _RB_H // 6}" width="600" height="{_RB_H // 6 + 1}" fill="{c}"/>'
              for i, c in enumerate(RAINBOW))
    + "</g>"
    + f"""
<!-- Kontur: Oberkoerper, Hals, Kopf, alles in einer Farbe -->
<path d="M190 1000 C195 835 300 748 440 724 L560 724 C700 748 805 835 810 1000 Z" fill="{CS['body']}"/>
<path d="M448 560 L552 560 L558 745 L442 745 Z" fill="{CS['body']}"/>
<ellipse cx="333" cy="430" rx="24" ry="44" fill="{CS['body']}"/>
<ellipse cx="667" cy="430" rx="24" ry="44" fill="{CS['body']}"/>
<path d="M500 200 C600 200 668 272 668 390 C668 520 600 628 500 628 C400 628 332 520 332 390 C332 272 400 200 500 200 Z"
      fill="{CS['body']}"/>
"""
)
SILHOUETTE_EYES = {"open": "", "closed": ""}
SILHOUETTE_MOUTHS = {k: f'<g transform="translate(500 540) scale(1.25) translate(-500 -555)">{v}</g>'
                     for k, v in mouth_shapes(CS).items()}


# ══ Alle Figuren ══════════════════════════════════════════════════════════════════════════

FIGURES = {
    "lupe": dict(base=LUPE_BASE, eyes=LUPE_EYES, mouths=LUPE_MOUTHS, overlay=LUPE_OVERLAY),
    "person": dict(base=PERSON_BASE, eyes=PERSON_EYES, mouths=PERSON_MOUTHS, overlay=PERSON_OVERLAY),
    "silhouette": dict(base=SILHOUETTE_BASE, eyes=SILHOUETTE_EYES, mouths=SILHOUETTE_MOUTHS, overlay=""),
}


def render(svg_path: pathlib.Path, png_path: pathlib.Path) -> None:
    subprocess.run(["rsvg-convert", "-w", "1000", "-h", "1000", "-o", str(png_path), str(svg_path)], check=True)


def build(name: str, fig: dict) -> None:
    src, frames = SRC / name, FRAMES / name
    src.mkdir(parents=True, exist_ok=True)
    frames.mkdir(parents=True, exist_ok=True)
    (src / "base.svg").write_text(svg(fig["base"]))
    (src / "overlay.svg").write_text(svg(fig["overlay"]))
    for k, v in fig["eyes"].items():
        (src / f"eyes_{k}.svg").write_text(svg(v))
    for k, v in fig["mouths"].items():
        (src / f"mouth_{k}.svg").write_text(svg(v))
    tmp = src / "tmp.svg"
    for m, mouth in fig["mouths"].items():
        for e, eyes in fig["eyes"].items():
            tmp.write_text(svg(fig["base"] + eyes + mouth + fig["overlay"]))
            render(tmp, frames / f"avatar_{m}_{e}.png")
    tmp.unlink()


def main() -> None:
    for name, fig in FIGURES.items():
        build(name, fig)


if __name__ == "__main__":
    main()
