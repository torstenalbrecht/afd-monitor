"""Einmaliger interaktiver Telegram-Login -- erzeugt die Session-Datei.

Muss LOKAL ausgefuehrt werden (nicht im Container), da ein SMS/App-Code
eingetippt werden muss. Erfordert Python 3.11+ in der lokalen venv.

Aufruf:
    mkdir -p data/telegram-session
    source .venv/bin/activate
    python scripts/telegram_login.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from telethon.sync import TelegramClient

from app.config import get_settings


def main():
    settings = get_settings()
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        print("Fehler: TELEGRAM_API_ID und TELEGRAM_API_HASH muessen in .env stehen.")
        sys.exit(1)

    session_path = Path(settings.telegram_session_name)
    session_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Erzeuge Session unter: {session_path}.session")

    with TelegramClient(settings.telegram_session_name, settings.telegram_api_id, settings.telegram_api_hash) as client:
        me = client.get_me()
        print(f"Erfolgreich eingeloggt als: {me.first_name} (@{me.username})")

    print("Fertig. Session-Datei auf den Server uebertragen (siehe README).")


if __name__ == "__main__":
    main()
