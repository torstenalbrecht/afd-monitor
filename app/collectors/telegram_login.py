"""Telegram-Session (neu) anmelden -- interaktiv, mit Terminal:

    docker compose exec app python -m app.collectors.telegram_login

Fragt Telefonnummer, Code (kommt in der Telegram-App) und ggf. das 2FA-Passwort ab und
schreibt die Session-Datei. Danach prueft es, ob ein Kanal lesbar ist.
Wichtig: Dieselbe Session darf nur auf EINEM Server laufen, sonst meldet Telegram sie ab.
"""
import os
import sys

from telethon.sync import TelegramClient

from app.config import get_settings


def main() -> int:
    s = get_settings()
    if not s.telegram_api_id or not s.telegram_api_hash:
        print("TELEGRAM_API_ID / TELEGRAM_API_HASH fehlen in der .env")
        return 1
    path = s.telegram_session_name + ".session"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    print(f"Session-Datei: {path} ({'vorhanden' if os.path.exists(path) else 'neu'})")
    with TelegramClient(s.telegram_session_name, s.telegram_api_id, s.telegram_api_hash) as client:
        me = client.get_me()
        print(f"Angemeldet als {me.first_name} (@{me.username or '-'})")
        probe = sys.argv[1] if len(sys.argv) > 1 else "AfD_Bund"
        try:
            msg = next(iter(client.iter_messages(probe, limit=1)), None)
            print(f"Test {probe}: letzter Beitrag {msg.date:%d.%m.%Y %H:%M}" if msg else f"Test {probe}: keine Beitraege")
        except Exception as e:
            print(f"Test {probe} fehlgeschlagen: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
