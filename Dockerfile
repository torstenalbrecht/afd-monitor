FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 build-essential libpq-dev \
    # Playwright-Abhaengigkeiten fuer Headless-Chromium
    libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 \
    libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 \
    libxrandr2 libgbm1 libasound2 \
    && rm -rf /var/lib/apt/lists/*

# Presseschau-Video (app/video, docs/video.md): ffmpeg, rsvg-convert (Sprecherfigur beim Build) und
# Rhubarb Lip Sync (Mundformen). Die Piper-Stimme liegt nicht im Image, sondern unter data/voices.
ARG RHUBARB_VERSION=1.14.0
ARG RHUBARB_SHA256=a9a9074862cff47b2d59b8bf399a678a3b0b74f9452ad6ad94cb292913dd8667
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg librsvg2-bin curl unzip \
    && curl -fsSL -o /tmp/rhubarb.zip \
       "https://github.com/DanielSWolf/rhubarb-lip-sync/releases/download/v${RHUBARB_VERSION}/Rhubarb-Lip-Sync-${RHUBARB_VERSION}-Linux.zip" \
    && echo "${RHUBARB_SHA256}  /tmp/rhubarb.zip" | sha256sum -c - \
    && unzip -q /tmp/rhubarb.zip -d /tmp/rhubarb \
    && mv "/tmp/rhubarb/Rhubarb-Lip-Sync-${RHUBARB_VERSION}-Linux" /opt/rhubarb \
    && rm -rf /tmp/rhubarb.zip /tmp/rhubarb /opt/rhubarb/extras /opt/rhubarb/tests \
    && apt-get purge -y curl unzip && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

# Browser an festen Ort statt /root/.cache, damit der Nicht-root-User sie findet
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    playwright install chromium --with-deps 2>/dev/null || \
    python -m playwright install chromium

COPY app app
COPY tests tests
COPY migrations migrations
COPY scripts scripts
COPY alembic.ini .

# Einzelbilder der Sprecherfigur aus der SVG-Quelle (nicht im Repo, siehe app/video/assets/.gitignore)
RUN python3 app/video/assets/build_avatar.py

# Nicht als root laufen (UID 1000 passt zum üblichen Host-User bei Bind-Mounts)
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data \
    && chown -R app:app /app /ms-playwright
USER app
