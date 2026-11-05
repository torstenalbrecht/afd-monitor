FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 build-essential libpq-dev \
    # Playwright-Abhaengigkeiten fuer Headless-Chromium
    libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 \
    libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 \
    libxrandr2 libgbm1 libasound2 \
    && rm -rf /var/lib/apt/lists/*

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

# Nicht als root laufen (UID 1000 passt zum üblichen Host-User bei Bind-Mounts)
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data \
    && chown -R app:app /app /ms-playwright
USER app
