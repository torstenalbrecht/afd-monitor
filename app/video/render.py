"""Rendert ein freigegebenes Presseschau-Video (9:16, 1080x1920, H.264/AAC) -- komplett lokal, ohne GPU.

1. Stimme   -- Piper, Satz fuer Satz. Aus den Satzlaengen ergeben sich die Untertitel-Zeiten.
2. Mund     -- Rhubarb Lip Sync (Phonetik-Modus, sprachunabhaengig) liefert, wann welche Mundform zu sehen ist.
3. Bild     -- Hintergrund und Untertitel mit Pillow, Sprecherfigur aus fertigen Einzelbildern (assets/frames,
               beim Docker-Build aus assets/build_avatar.py erzeugt), zusammengesetzt mit ffmpeg.

Die Sprecherfigur ist eine eigene, gezeichnete Figur (assets/build_avatar.py) und keiner realen Person nachgebildet.
Im Bild steht dauerhaft "KI-Sprecherfigur"; Begruessung und Abspann mit KI-Hinweis setzt app.video.script.

Aufruf:
    python -m app.video.render --date YYYY-MM-DD     # einen freigegebenen Entwurf rendern
    python -m app.video.render --pending             # alle freigegebenen, noch nicht gerenderten
"""
import json
import logging
import random
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import VideoDraft
from app.video.script import datum_lang, intro_outro, sentences

logger = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
FRAMES = HERE / "assets" / "frames"          # je Figur ein Unterordner (assets/build_avatar.py)
# Waehlbare Sprecherfiguren (Schluessel = Ordner unter FRAMES). Auswahl unter /admin/video, Vorgabe VIDEO_AVATAR.
AVATARS = {"lupe": "Lupe (Logo-Figur)", "person": "Gezeichnete Person", "silhouette": "Silhouette vor Regenbogen"}
AVATAR_STATE_KEY = "video:avatar"
FONTS = HERE.parent / "static" / "fonts"
W, H = 1080, 1920
FPS = 30
# Reels-Sicherheitsbereich: unten (Bildunterschrift) und rechts (Buttons) legt Instagram eigene Elemente ueber das Video.
AVATAR_SIZE, AVATAR_X, AVATAR_Y = 820, 130, 320
CARD = (60, 1180, 940, 1530)             # Untertitel-Kasten
PILL = (60, 1556, 420, 1620)             # dauerhafter Hinweis "KI-Sprecherfigur"
PAUSE = 0.28                              # Sekunden Stille zwischen Saetzen
BLINK = 0.12
STALE_RENDER = timedelta(minutes=20)      # "rendering" laenger als das gilt als abgebrochen

C_BG, C_BG2, C_NAVY, C_ACCENT, C_TEXT = "#EDE6DA", "#E2D7C5", "#1F3B5C", "#F2B33D", "#1B1B22"


def avatar_choice(db: Optional[Session] = None) -> str:
    """Gewaehlte Sprecherfigur: Auswahl unter /admin/video (app_state), sonst VIDEO_AVATAR, sonst lupe."""
    name = None
    if db is not None:
        from app.models import AppState
        row = db.get(AppState, AVATAR_STATE_KEY)
        name = row.value if row else None
    name = name or get_settings().video_avatar
    return name if name in AVATARS else "lupe"


def frames_dir(name: str) -> Path:
    return FRAMES / (name if name in AVATARS else "lupe")


@dataclass
class Segment:
    text: str
    start: float
    end: float


# ── 1. Stimme ─────────────────────────────────────────────────────────────────────────────────

def _piper_synth(model: str, length_scale: float) -> Callable[[str, Path], None]:
    from piper import PiperVoice, SynthesisConfig
    voice = PiperVoice.load(model)
    cfg = SynthesisConfig(length_scale=length_scale)

    def synth(text: str, out: Path) -> None:
        with wave.open(str(out), "wb") as wf:
            voice.synthesize_wav(text, wf, syn_config=cfg)
    return synth


def speak(parts: list, workdir: Path, synth: Callable[[str, Path], None]) -> tuple:
    """Spricht jeden Satz einzeln, fuegt Pausen ein. Gibt (wav, [Segment je Satz], Dauer) zurueck."""
    frames, params, segs, t = [], None, [], 0.0
    for i, text in enumerate(parts):
        p = workdir / f"s{i:03d}.wav"
        synth(text, p)
        with wave.open(str(p), "rb") as wf:
            if params is None:
                params = wf.getparams()
            data = wf.readframes(wf.getnframes())
            dur = wf.getnframes() / wf.getframerate()
        silence = b"\x00" * int(PAUSE * params.framerate) * params.sampwidth * params.nchannels
        frames += [data, silence]
        segs.append(Segment(text, t, t + dur))
        t += dur + PAUSE
    out = workdir / "voice.wav"
    with wave.open(str(out), "wb") as wf:
        wf.setparams(params)
        wf.writeframes(b"".join(frames))
    return out, segs, t


# ── 2. Mundformen ─────────────────────────────────────────────────────────────────────────────

def lipsync(wav: Path, rhubarb_bin: str) -> list:
    res = subprocess.run([rhubarb_bin, "-q", "-r", "phonetic", "-f", "json", "--machineReadable", str(wav)],
                         check=True, capture_output=True, text=True, timeout=600)
    return json.loads(res.stdout)["mouthCues"]


def _blinks(duration: float, seed: int) -> list:
    rnd, t, out = random.Random(seed), 1.2, []
    while t < duration - 0.4:
        out.append(t)
        t += rnd.uniform(2.5, 5.0)
    return out


def avatar_timeline(cues: list, duration: float, seed: int = 7) -> list:
    """(Mundform, Augen, Sekunden) -- Mundformen aus Rhubarb, dazu zufaelliges Blinzeln."""
    cuts = {0.0, duration}
    for c in cues:
        cuts.update((c["start"], c["end"]))
    blinks = _blinks(duration, seed)
    for b in blinks:
        cuts.update((b, b + BLINK))
    cuts = sorted(t for t in cuts if 0 <= t <= duration)
    out = []
    for a, b in zip(cuts, cuts[1:]):
        if b - a < 1e-4:
            continue
        mid = (a + b) / 2
        mouth = next((c["value"] for c in cues if c["start"] <= mid < c["end"]), "X")
        if mouth not in "ABCDEFGHX":
            mouth = "X"
        eyes = "closed" if any(x <= mid < x + BLINK for x in blinks) else "open"
        out.append((mouth, eyes, b - a))
    return out


# ── 3. Bild ───────────────────────────────────────────────────────────────────────────────────

def _font(bold: bool, size: int):
    from PIL import ImageFont
    for name in (("Inter-Bold.otf",) if bold else ("Inter-Regular.otf",)) + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",):
        for base in (FONTS, Path("/usr/share/fonts/truetype/dejavu")):
            if (base / name).exists():
                return ImageFont.truetype(str(base / name), size)
    return ImageFont.load_default(size)


def _wrap(text: str, font, width: int) -> list:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if font.getlength(trial) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    return lines + ([cur] if cur else [])


def background(path: Path, day: date) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W, H), C_BG)
    d = ImageDraw.Draw(img)
    d.ellipse((160, 350, 920, 1110), fill=C_BG2)
    d.rectangle((0, 0, W, 290), fill=C_NAVY)
    d.text((80, 70), "Presseschau", font=_font(True, 84), fill="#FFFFFF")
    d.text((80, 190), f"AfD-Monitor · {datum_lang(day)}", font=_font(False, 40), fill=C_ACCENT)
    d.rounded_rectangle(CARD, radius=28, fill="#FFFFFF")
    d.rounded_rectangle((CARD[0], CARD[1], CARD[0] + 16, CARD[3]), radius=8, fill=C_ACCENT)
    pill = PILL
    d.rounded_rectangle(pill, radius=32, fill=C_NAVY)
    f = _font(False, 32)
    label = "KI-Sprecherfigur"
    d.text(((pill[0] + pill[2] - f.getlength(label)) / 2, pill[1] + 13), label, font=f, fill="#FFFFFF")
    img.save(path)


def subtitle_chunks(segs: list, max_chars: int = 64) -> list:
    """Teilt Saetze in Untertitel von hoechstens ca. zwei Zeilen; Zeit anteilig nach Zeichen."""
    out = []
    for s in segs:
        words, chunks, cur = s.text.split(), [], ""
        for w in words:
            if len(cur) + len(w) + 1 > max_chars and cur:
                chunks.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            chunks.append(cur)
        total = sum(len(c) for c in chunks) or 1
        t = s.start
        for c in chunks:
            dt = (s.end - s.start) * len(c) / total
            out.append(Segment(c, t, t + dt))
            t += dt
    return out


def subtitle_image(path: Path, text: str) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if text:
        d = ImageDraw.Draw(img)
        f = _font(True, 50)
        x0, y0, x1, y1 = CARD
        lines = _wrap(text, f, x1 - x0 - 120)[:4]
        lh = 66
        y = (y0 + y1) / 2 - lh * len(lines) / 2
        for line in lines:
            d.text(((x0 + 16 + x1 - f.getlength(line)) / 2, y), line, font=f, fill=C_TEXT)
            y += lh
    img.save(path)


def _concat_list(path: Path, items: list) -> None:
    """items: [(Datei, Sekunden)] -> ffmpeg-concat-Datei (letztes Bild doppelt, sonst ignoriert ffmpeg die Dauer)."""
    lines = [f"file '{f}'\nduration {d:.4f}" for f, d in items]
    lines.append(f"file '{items[-1][0]}'")
    path.write_text("\n".join(lines) + "\n")


def compose(out: Path, workdir: Path, day: date, wav: Path, duration: float, cues: list, segs: list,
            frames: Optional[Path] = None) -> None:
    bg = workdir / "bg.png"
    background(bg, day)

    frames = frames or frames_dir(avatar_choice())
    av = [(frames / f"avatar_{m}_{e}.png", d) for m, e, d in avatar_timeline(cues, duration, seed=day.toordinal())]
    _concat_list(workdir / "avatar.txt", av)

    subs, t, n = [], 0.0, 0
    for c in subtitle_chunks(segs):
        if c.start > t + 1e-3:
            subs.append(("", c.start - t))
        subs.append((c.text, c.end - c.start))
        t = c.end
    if duration > t:
        subs.append(("", duration - t))
    sub_items = []
    for text, d in subs:
        p = workdir / f"sub{n:03d}.png"
        subtitle_image(p, text)
        sub_items.append((p, d))
        n += 1
    _concat_list(workdir / "subs.txt", sub_items)

    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-loop", "1", "-framerate", str(FPS), "-i", str(bg),
           "-f", "concat", "-safe", "0", "-i", str(workdir / "avatar.txt"),
           "-f", "concat", "-safe", "0", "-i", str(workdir / "subs.txt"),
           "-i", str(wav),
           "-filter_complex",
           f"[1:v]fps={FPS},scale={AVATAR_SIZE}:{AVATAR_SIZE}[av];[2:v]fps={FPS}[sb];"
           f"[0:v][av]overlay={AVATAR_X}:{AVATAR_Y}[t];[t][sb]overlay=0:0,format=yuv420p[v]",
           "-map", "[v]", "-map", "3:a", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
           "-t", f"{duration:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
           "-profile:v", "high", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, timeout=900)


# ── Ablauf ────────────────────────────────────────────────────────────────────────────────────

def render_video(day: date, script_text: str, out: Path, synth: Optional[Callable] = None,
                 lipsync_fn: Optional[Callable] = None, avatar: Optional[str] = None) -> float:
    s = get_settings()
    intro, outro = intro_outro(day)
    parts = [intro] + sentences(script_text) + sentences(outro)
    synth = synth or _piper_synth(s.video_voice_model, s.video_length_scale)
    with tempfile.TemporaryDirectory(prefix="video-") as tmp:
        tmp = Path(tmp)
        wav, segs, duration = speak(parts, tmp, synth)
        cues = (lipsync_fn or (lambda w: lipsync(w, s.video_rhubarb_bin)))(wav)
        partial = out.with_suffix(".part.mp4")
        compose(partial, tmp, day, wav, duration, cues, segs, frames=frames_dir(avatar or avatar_choice()))
        partial.replace(out)
    return duration


def claim(db: Session, draft_id) -> bool:
    """approved -> rendering, atomar. Verhindert doppeltes Rendern (Klick + Job gleichzeitig)."""
    res = db.execute(update(VideoDraft).where(VideoDraft.id == draft_id, VideoDraft.status == "approved")
                     .values(status="rendering", error=None))
    db.commit()
    return res.rowcount == 1


def render_draft(db: Session, draft_id, **kw) -> VideoDraft:
    draft = db.get(VideoDraft, draft_id)
    if not draft or not claim(db, draft_id):
        return draft
    db.refresh(draft)
    s = get_settings()
    outdir = Path(s.video_output_dir)
    outdir.mkdir(parents=True, exist_ok=True)
    name = f"presseschau-{draft.day.isoformat()}.mp4"
    text_at_claim = draft.script_text
    try:
        kw.setdefault("avatar", avatar_choice(db))
        duration = render_video(draft.day, draft.script_text, outdir / name, **kw)
    except Exception as exc:          # Fehler sichtbar unter /admin/video, nicht nur im Log
        logger.exception("Video %s: Rendern fehlgeschlagen", draft.day)
        db.refresh(draft)
        draft.status, draft.error = "failed", f"{type(exc).__name__}: {exc}"[:2000]
        db.commit()
        return draft
    db.refresh(draft)
    if draft.status != "rendering" or draft.script_text != text_at_claim:
        logger.info("Video %s: Entwurf wurde waehrend des Renderns geaendert, Ergebnis verworfen", draft.day)
        (outdir / name).unlink(missing_ok=True)
        return draft
    draft.status, draft.video_file = "rendered", name
    draft.duration_seconds = round(duration)
    draft.rendered_at = datetime.now(timezone.utc)
    db.commit()
    return draft


def is_stale(draft: VideoDraft) -> bool:
    ref = draft.approved_at or draft.updated_at
    if not ref:
        return True
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return draft.status == "rendering" and datetime.now(timezone.utc) - ref > STALE_RENDER


def tools_missing() -> list:
    """Was fuer das Rendern fehlt -- wird auf /admin/video angezeigt."""
    s = get_settings()
    missing = []
    figs = [n for n in AVATARS if not (frames_dir(n) / "avatar_X_open.png").is_file()]
    if figs:
        missing.append(f"Bilder der Sprecherfigur {', '.join(figs)} (python3 app/video/assets/build_avatar.py)")
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    if not Path(s.video_rhubarb_bin).exists():
        missing.append(f"Rhubarb ({s.video_rhubarb_bin})")
    if not Path(s.video_voice_model).exists():
        missing.append(f"Piper-Stimme ({s.video_voice_model})")
    else:
        if not Path(s.video_voice_model + ".json").exists():
            missing.append(f"Stimmen-Konfiguration ({s.video_voice_model}.json)")
    try:
        import piper  # noqa: F401
    except ImportError:
        missing.append("Python-Paket piper-tts")
    return missing


if __name__ == "__main__":
    import argparse
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="Freigegebenes Presseschau-Video rendern")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--date", help="YYYY-MM-DD")
    g.add_argument("--pending", action="store_true", help="alle freigegebenen, noch nicht gerenderten Entwuerfe")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with SessionLocal() as db:
        q = select(VideoDraft.id).where(VideoDraft.status == "approved")
        if a.date:
            q = q.where(VideoDraft.day == date.fromisoformat(a.date))
        ids = list(db.scalars(q))
        if not ids:
            print("Nichts zu rendern (nur freigegebene Entwuerfe werden gerendert).")
        for i in ids:
            d = render_draft(db, i)
            print(f"{d.day}: {d.status}" + (f" -> {d.video_file}" if d.video_file else "") + (f" ({d.error})" if d.error else ""))
