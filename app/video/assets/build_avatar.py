"""Erzeugt die Sprecherfigur des Presseschau-Videos: die Lupe aus dem AfD-Monitor-Logo als Figur.

Eigene Zeichnung, keiner realen Person und keiner bekannten Figur nachgebildet. Das Gesicht sitzt im Glas der Lupe,
der Griff zeigt wie im Logo nach rechts unten.

Ausgabe: src/*.svg (Ebenen) und frames/avatar_<Mundform>_<open|closed>.png (1000x1000, transparent).
Neu bauen nach Aenderungen an Farben/Formen:  python3 app/video/assets/build_avatar.py   (braucht rsvg-convert)
Mundformen A-H und X entsprechen Rhubarb Lip Sync.

Ebenen (alle viewBox 0 0 1000 1000, transparenter Hintergrund):
  base.svg              Griff, Fassung, Glas, Augenbrauen (ohne Augen und Mund)
  eyes_open.svg / eyes_closed.svg
  glasses.svg           Spiegelung auf dem Glas (liegt ueber Augen und Mund)
  mouth_<A..H,X>.svg    Mundformen nach Rhubarb Lip Sync
"""
import pathlib
import subprocess

OUT = pathlib.Path(__file__).resolve().parent
SRC = OUT / "src"
FRAMES = OUT / "frames"

C = dict(
    rim="#1F3B5C", rim_hi="#2E5682", rim_dark="#162B44",      # Fassung: Navy wie im Video
    glass="#F4F8FC", glass_edge="#D5E3F1",                    # Glas: helles Blau-Weiss
    handle="#1F3B5C", grip="#F2B33D", grip_dark="#C98F22",     # Griff mit Akzent-Gelb
    line="#1B1B22", mouth="#6E2A2E", tongue="#D8656B", teeth="#FFFFFF", lip="#B8625E",
    eye_white="#FFFFFF", cheek="#E77F7A",
)

# Mittelpunkt und Radius des Glases; Gesicht und Mund richten sich danach
CX, CY, R = 470, 420, 300
RIM = 46


def svg(body: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000" '
        'width="1000" height="1000">' + body + "</svg>"
    )


BASE = f"""
<!-- Griff (unter der Fassung), schraeg nach rechts unten wie im Logo -->
<g transform="rotate(-45 {CX} {CY})">
  <rect x="{CX - 34}" y="{CY + R + 10}" width="68" height="80" rx="10" fill="{C['rim_dark']}"/>
  <rect x="{CX - 46}" y="{CY + R + 80}" width="92" height="250" rx="46" fill="{C['grip']}"/>
  <rect x="{CX - 46}" y="{CY + R + 150}" width="92" height="12" fill="{C['grip_dark']}" opacity="0.5"/>
  <rect x="{CX - 46}" y="{CY + R + 200}" width="92" height="12" fill="{C['grip_dark']}" opacity="0.5"/>
  <rect x="{CX - 46}" y="{CY + R + 250}" width="92" height="12" fill="{C['grip_dark']}" opacity="0.5"/>
</g>
<!-- Glas -->
<circle cx="{CX}" cy="{CY}" r="{R}" fill="{C['glass']}"/>
<circle cx="{CX}" cy="{CY}" r="{R - 18}" fill="none" stroke="{C['glass_edge']}" stroke-width="22"/>
<!-- Fassung -->
<circle cx="{CX}" cy="{CY}" r="{R}" fill="none" stroke="{C['rim']}" stroke-width="{RIM}"/>
<path d="M{CX - R * 0.80:.0f} {CY - R * 0.62:.0f} A{R} {R} 0 0 1 {CX + R * 0.30:.0f} {CY - R * 0.95:.0f}"
      stroke="{C['rim_hi']}" stroke-width="12" fill="none" stroke-linecap="round"/>
<!-- Wangen -->
<ellipse cx="{CX - 150}" cy="{CY + 95}" rx="42" ry="24" fill="{C['cheek']}" opacity="0.30"/>
<ellipse cx="{CX + 150}" cy="{CY + 95}" rx="42" ry="24" fill="{C['cheek']}" opacity="0.30"/>
<!-- Augenbrauen -->
<path d="M{CX - 150} {CY - 105} Q{CX - 100} {CY - 130} {CX - 50} {CY - 108}" stroke="{C['line']}" stroke-width="13"
      fill="none" stroke-linecap="round"/>
<path d="M{CX + 50} {CY - 108} Q{CX + 100} {CY - 130} {CX + 150} {CY - 105}" stroke="{C['line']}" stroke-width="13"
      fill="none" stroke-linecap="round"/>
"""

# Spiegelung auf dem Glas -- liegt ueber Augen und Mund (Name glasses.svg bleibt fuer render.py/Doku gleich)
GLASSES = f"""
<path d="M{CX - 210} {CY - 70} Q{CX - 200} {CY - 190} {CX - 90} {CY - 225}" stroke="#FFFFFF" stroke-opacity="0.85"
      stroke-width="20" fill="none" stroke-linecap="round"/>
<circle cx="{CX - 225}" cy="{CY - 15}" r="11" fill="#FFFFFF" fill-opacity="0.85"/>
"""

EX, EY = 100, CY - 40       # Augen: Abstand von der Mitte, Hoehe
EYES = {
    "open": f"""
<ellipse cx="{CX - EX}" cy="{EY}" rx="42" ry="50" fill="{C['eye_white']}" stroke="{C['line']}" stroke-width="6"/>
<ellipse cx="{CX + EX}" cy="{EY}" rx="42" ry="50" fill="{C['eye_white']}" stroke="{C['line']}" stroke-width="6"/>
<circle cx="{CX - EX + 6}" cy="{EY + 6}" r="21" fill="{C['line']}"/>
<circle cx="{CX + EX + 6}" cy="{EY + 6}" r="21" fill="{C['line']}"/>
<circle cx="{CX - EX + 13}" cy="{EY - 2}" r="7" fill="#FFFFFF"/>
<circle cx="{CX + EX + 13}" cy="{EY - 2}" r="7" fill="#FFFFFF"/>
""",
    "closed": f"""
<path d="M{CX - EX - 36} {EY + 4} Q{CX - EX} {EY + 26} {CX - EX + 36} {EY + 4}" stroke="{C['line']}" stroke-width="8"
      fill="none" stroke-linecap="round"/>
<path d="M{CX + EX - 36} {EY + 4} Q{CX + EX} {EY + 26} {CX + EX + 36} {EY + 4}" stroke="{C['line']}" stroke-width="8"
      fill="none" stroke-linecap="round"/>
""",
}

L = C["line"]


def open_mouth(top, bottom, half_w, teeth_h=0, tongue=None):
    """Offener Mund um x=500 (wird spaeter ins Glas verschoben und vergroessert)."""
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


_MOUTHS = {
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

# Mundformen sind um (500, 555) gezeichnet; im Glas sitzen sie bei (CX, CY + 125) und 1,7-mal groesser
MOUTH_SCALE, MOUTH_X, MOUTH_Y = 1.7, CX, CY + 125
MOUTHS = {k: f'<g transform="translate({MOUTH_X} {MOUTH_Y}) scale({MOUTH_SCALE}) translate(-500 -555)">{v}</g>'
          for k, v in _MOUTHS.items()}


def render(svg_path: pathlib.Path, png_path: pathlib.Path) -> None:
    subprocess.run(["rsvg-convert", "-w", "1000", "-h", "1000", "-o", str(png_path), str(svg_path)], check=True)


def main() -> None:
    SRC.mkdir(exist_ok=True)
    (SRC / "base.svg").write_text(svg(BASE))
    for k, v in EYES.items():
        (SRC / f"eyes_{k}.svg").write_text(svg(v))
    (SRC / "glasses.svg").write_text(svg(GLASSES))
    for k, v in MOUTHS.items():
        (SRC / f"mouth_{k}.svg").write_text(svg(v))
    FRAMES.mkdir(exist_ok=True)
    for m, mouth in MOUTHS.items():
        for e, eyes in EYES.items():
            full = OUT / "tmp.svg"
            full.write_text(svg(BASE + eyes + mouth + GLASSES))
            render(full, FRAMES / f"avatar_{m}_{e}.png")
    (OUT / "tmp.svg").unlink()


if __name__ == "__main__":
    main()
