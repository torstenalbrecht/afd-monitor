"""Erzeugt die Sprecherfigur des Presseschau-Videos (eigene Zeichnung, keiner realen Person nachgebildet).

Ausgabe: src/*.svg (Ebenen) und frames/avatar_<Mundform>_<open|closed>.png (1000x1000, transparent).
Neu bauen nach Aenderungen an Farben/Formen:  python3 app/video/assets/build_avatar.py   (braucht rsvg-convert)
Mundformen A-H und X entsprechen Rhubarb Lip Sync.

Layers (all share viewBox 0 0 1000 1000, transparent background):
  base.svg            body, head, hair, glasses (no eyes, no mouth)
  eyes_open.svg / eyes_closed.svg
  mouth_<A..H,X>.svg  Rhubarb Lip Sync mouth shapes
Frames: frames/avatar_<mouth>_<open|closed>.png  (composited, 1000x1000)
"""
import pathlib
import subprocess

OUT = pathlib.Path(__file__).resolve().parent
SRC = OUT / "src"
FRAMES = OUT / "frames"

C = dict(
    skin="#E3A782", skin_shade="#C98B66", cheek="#E77F7A",
    hair="#2B2F4A", hair_hi="#3C4266",
    jacket="#1F3B5C", jacket_hi="#2A4C74", shirt="#F2EEE6",
    line="#3A2422", mouth="#6E2A2E", tongue="#D8656B", teeth="#FFFFFF",
    lip="#B8625E", glass="#1E1E28", accent="#F2B33D",
)

def svg(body: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000" '
        'width="1000" height="1000">' + body + "</svg>"
    )

BASE = f"""
<!-- neck -->
<path d="M458 590 L542 590 L546 735 L454 735 Z" fill="{C['skin_shade']}"/>
<!-- torso -->
<path d="M200 1000 C205 830 300 745 425 718 L500 770 L575 718 C700 745 795 830 800 1000 Z" fill="{C['jacket']}"/>
<path d="M425 718 L500 770 L470 870 L395 740 Z" fill="{C['jacket_hi']}"/>
<path d="M575 718 L500 770 L530 870 L605 740 Z" fill="{C['jacket_hi']}"/>
<path d="M432 712 L500 795 L568 712 L548 704 L500 760 L452 704 Z" fill="{C['shirt']}"/>
<path d="M452 704 L500 760 L548 704 Z" fill="{C['skin_shade']}"/>
<!-- lapel mic -->
<rect x="606" y="812" width="16" height="30" rx="8" fill="#15151c"/>
<rect x="611" y="840" width="6" height="16" fill="#15151c"/>
<!-- accent pin -->
<circle cx="395" cy="830" r="12" fill="{C['accent']}"/>
<!-- back hair -->
<path d="M318 470 C290 270 400 178 505 178 C620 178 712 265 684 470 C680 540 662 572 640 572 C620 572 612 555 612 540 L388 540 C388 555 380 572 360 572 C338 572 320 540 318 470 Z" fill="{C['hair']}"/>
<!-- ears -->
<ellipse cx="338" cy="455" rx="24" ry="40" fill="{C['skin_shade']}"/>
<ellipse cx="662" cy="455" rx="24" ry="40" fill="{C['skin_shade']}"/>
<!-- face -->
<path d="M342 400 C342 288 412 232 500 232 C588 232 658 288 658 400 L658 455 C658 560 590 640 500 640 C410 640 342 560 342 455 Z" fill="{C['skin']}"/>
<!-- cheeks -->
<ellipse cx="405" cy="520" rx="34" ry="20" fill="{C['cheek']}" opacity="0.28"/>
<ellipse cx="595" cy="520" rx="34" ry="20" fill="{C['cheek']}" opacity="0.28"/>
<!-- fringe -->
<path d="M332 405 C318 270 410 200 515 200 C620 200 690 275 668 405 C650 345 615 300 560 292 C590 318 600 340 602 352 C540 318 470 300 410 312 C380 330 350 365 332 405 Z" fill="{C['hair']}"/>
<path d="M420 236 C470 214 545 214 590 236 C548 228 470 230 420 236 Z" fill="{C['hair_hi']}"/>
<!-- eyebrows -->
<path d="M405 372 Q440 356 475 370" stroke="{C['hair']}" stroke-width="10" fill="none" stroke-linecap="round"/>
<path d="M525 370 Q560 356 595 372" stroke="{C['hair']}" stroke-width="10" fill="none" stroke-linecap="round"/>
<!-- nose -->
<path d="M503 452 Q486 495 500 505 Q510 508 518 502" stroke="{C['skin_shade']}" stroke-width="7" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
"""

GLASSES = f"""
<circle cx="440" cy="435" r="50" fill="#ffffff" fill-opacity="0.12" stroke="{C['glass']}" stroke-width="7"/>
<circle cx="560" cy="435" r="50" fill="#ffffff" fill-opacity="0.12" stroke="{C['glass']}" stroke-width="7"/>
<path d="M488 428 Q500 418 512 428" stroke="{C['glass']}" stroke-width="7" fill="none"/>
<path d="M390 430 L345 420" stroke="{C['glass']}" stroke-width="7" stroke-linecap="round"/>
<path d="M610 430 L655 420" stroke="{C['glass']}" stroke-width="7" stroke-linecap="round"/>
<path d="M412 410 Q425 398 440 396" stroke="#ffffff" stroke-opacity="0.6" stroke-width="5" fill="none" stroke-linecap="round"/>
<path d="M532 410 Q545 398 560 396" stroke="#ffffff" stroke-opacity="0.6" stroke-width="5" fill="none" stroke-linecap="round"/>
"""

EYES = {
    "open": f"""
<ellipse cx="440" cy="438" rx="12" ry="15" fill="{C['line']}"/>
<ellipse cx="560" cy="438" rx="12" ry="15" fill="{C['line']}"/>
<circle cx="445" cy="432" r="4" fill="#fff"/>
<circle cx="565" cy="432" r="4" fill="#fff"/>
""",
    "closed": f"""
<path d="M426 440 Q440 450 454 440" stroke="{C['line']}" stroke-width="6" fill="none" stroke-linecap="round"/>
<path d="M546 440 Q560 450 574 440" stroke="{C['line']}" stroke-width="6" fill="none" stroke-linecap="round"/>
""",
}

L = C["line"]
def open_mouth(top, bottom, half_w, teeth_h=0, tongue=None):
    """Generic open mouth centred at x=500: top/bottom y, half width."""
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

MOUTHS = {
    # X: rest, relaxed slight smile
    "X": f'<path d="M470 552 Q500 564 530 552" stroke="{L}" stroke-width="6" fill="none" stroke-linecap="round"/>',
    # A: closed, lips pressed (P, B, M)
    "A": f'<path d="M466 553 L534 553" stroke="{L}" stroke-width="7" stroke-linecap="round"/>'
         f'<path d="M478 563 Q500 568 522 563" stroke="{C["lip"]}" stroke-width="5" fill="none" stroke-linecap="round"/>',
    # B: slightly open, clenched teeth (K, S, T, EE)
    "B": open_mouth(543, 568, 34, teeth_h=12),
    # C: open (EH, AE)
    "C": open_mouth(538, 585, 37, teeth_h=11, tongue=(582, 22, 10)),
    # D: wide open (AA)
    "D": open_mouth(534, 604, 44, teeth_h=11, tongue=(600, 26, 14)),
    # E: slightly rounded (AO, ER)
    "E": open_mouth(538, 584, 26, teeth_h=8, tongue=(582, 16, 9)),
    # F: puckered (UW, OW, W)
    "F": f'<ellipse cx="500" cy="557" rx="13" ry="15" fill="{C["mouth"]}" stroke="{C["lip"]}" stroke-width="9"/>'
         f'<ellipse cx="500" cy="557" rx="20" ry="22" fill="none" stroke="{L}" stroke-width="3"/>',
    # G: F/V, upper teeth on lower lip
    "G": open_mouth(543, 566, 32, teeth_h=16)
         + f'<path d="M474 566 Q500 574 526 566" stroke="{C["lip"]}" stroke-width="6" fill="none" stroke-linecap="round"/>',
    # H: L sound, tongue raised behind teeth
    "H": open_mouth(538, 586, 36, teeth_h=8, tongue=(552, 20, 13)),
}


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
            full.write_text(svg(BASE + eyes + GLASSES + mouth))
            render(full, FRAMES / f"avatar_{m}_{e}.png")
    (OUT / "tmp.svg").unlink()


if __name__ == "__main__":
    main()
