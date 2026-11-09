# Presseschau als Video (KI-Sprecherfigur)

Jeden Morgen entsteht aus der bundesweiten Presseschau ein kurzer Sprechtext. Nach deiner Freigabe unter
`/admin/video` liest eine gezeichnete Sprecherfigur ihn vor. Das Ergebnis ist ein Hochformat-Video (1080×1920,
H.264/AAC) für Instagram Reels und X. Alles läuft lokal auf der CPU, ohne GPU und ohne externen Dienst
(außer dem LLM für den Sprechtext, wie bei der Presseschau).

## Ablauf

1. **07:05 – Entwurf** (`video_script` in `deploy/jobs.conf`): Das Modell schreibt Kurztitel und Sprechtext
   (120–180 Wörter) nur aus der Presseschau. Der Code prüft Länge, Satzlänge, Zahlen (nur aus der Presseschau),
   Zitate, Links/Markdown und Einstufungen in eigener Stimme. Die Prüfhinweise stehen auf der Freigabeseite.
2. **Freigabe** unter `/admin/video`: Text lesen, ändern, „Freigeben und rendern“. Bei Prüfhinweisen
   muss die Freigabe ausdrücklich bestätigt werden.
3. **Rendern** (im App-Container, meist 1–3 Minuten): Piper spricht Satz für Satz, Rhubarb berechnet die
   Mundformen, ffmpeg setzt Figur, Untertitel und Hinweis „KI-Sprecherfigur“ zusammen.
4. **Veröffentlichen** (vorerst von Hand): Video herunterladen, Beschreibung kopieren, in der Instagram- bzw.
   X-App hochladen. Bei Instagram das Label „KI-Info“ setzen (siehe unten).

Begrüßung und Abspann mit KI-Hinweis setzt der Code (`app/video/script.py: intro_outro`). Wer den Sprechtext
nach der Freigabe ändert, verwirft das fertige Video, und es braucht eine neue Freigabe.

## Einrichtung

```bash
# 1. Stimme (Piper, deutsch). Beide Dateien gehören zusammen.
mkdir -p data/voices data/videos
cd data/voices
curl -LO https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium/de_DE-thorsten-medium.onnx
curl -LO https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium/de_DE-thorsten-medium.onnx.json
cd ../..
sudo chown -R 1000:1000 data/videos          # der App-Container läuft als UID 1000

# 2. .env
VIDEO_ENABLED=true

# 3. Image neu bauen (ffmpeg, Rhubarb, piper-tts), Migration, Timer
docker compose build app && docker compose up -d app
docker compose run --rm app alembic upgrade head
sudo ./deploy/install-timers.sh
```

`/admin/video` zeigt oben an, ob noch etwas fehlt (ffmpeg, Rhubarb, Stimme, piper-tts).

Andere Stimmen: Unter https://huggingface.co/rhasspy/piper-voices gibt es weitere deutsche Stimmen
(z. B. `kerstin`, `eva_k`, `thorsten` in `high`). Mit `VIDEO_VOICE_MODEL=data/voices/<datei>.onnx` umstellen und vorher
die Lizenz der Stimme prüfen (steht in der `MODEL_CARD` der Stimme). `VIDEO_LENGTH_SCALE=1.1` spricht etwas langsamer.

Von Hand:

```bash
docker compose run --rm app python -m app.video.script --dry-run       # Sprechtext ansehen, nichts speichern
docker compose run --rm app python -m app.video.script --force         # Entwurf für die neueste Presseschau neu erzeugen
docker compose run --rm app python -m app.video.render --pending       # freigegebene, nicht gerenderte Entwürfe rendern
```

## Kennzeichnung

- **Im Video**: dauerhafter Hinweis „KI-Sprecherfigur“, im Abspann gesprochen: KI-Sprecherfigur, Text von einem
  Menschen geprüft und freigegeben.
- **Beschreibung**: Standardtext mit Hinweis nach EU AI Act Art. 50 und Link zur Presseschau mit allen Quellen.
- **Instagram**: Seit 31.08.2026 verlangt Instagram für Profile mit KI-generierten Personen das Label
  „AI-generated profile“ (Profil bearbeiten). Ohne Label wird die Reichweite gedrosselt. Zusätzlich beim
  Hochladen „KI-Info“ einschalten.
- **X**: Kein eigener KI-Schalter. Der Hinweis steht im Video und in der Beschreibung.

## Sprecherfigur

Zwei Figuren, beide eigene Zeichnungen und keiner realen Person nachgebildet:

- `lupe`: die Lupe aus dem AfD-Monitor-Logo, Gesicht im Glas (Standard)
- `person`: gezeichnete Sprecherfigur mit Brille und Jackett
- `silhouette`: dunkle Kontur vor einer Regenbogen-Scheibe, nur der Mund bewegt sich (kein Blinzeln)

**Wählen:** unter `/admin/video` im Abschnitt „Sprecherfigur“ (mit Vorschau). Die Wahl gilt für alle Videos, die
danach gerendert werden; fertige Videos behalten ihre Figur, bis man sie neu rendert. Ohne Auswahl gilt
`VIDEO_AVATAR` aus der `.env` (Standard `lupe`).

Quelle: `app/video/assets/build_avatar.py` (SVG-Ebenen → `frames/<figur>/avatar_<Mundform>_<open|closed>.png`).
Nach Änderungen an Farben oder Formen neu bauen (`python3 app/video/assets/build_avatar.py`, braucht
`rsvg-convert`; im Docker-Image passiert das beim Build). Die Mundformen A–H und X entsprechen Rhubarb Lip Sync.
Eine weitere Figur: in `build_avatar.py` unter `FIGURES` und in `app/video/render.py` unter `AVATARS` eintragen.

## Noch offen

- Automatischer Upload: Instagram Graph API (Business-Konto, App-Prüfung durch Meta, Video muss unter einer
  öffentlichen URL abrufbar sein) und X API (kostenpflichtig). Bis dahin von Hand.
