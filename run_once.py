"""Single scrape pass for GitHub Actions: scrape -> Telegram alerts -> exit."""
import os
import sys
import time
import httpx
from sniper import HardwareWatcher

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT = os.environ.get("ADMIN_CHAT_ID", "")


def send(text: str) -> None:
    r = httpx.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={"chat_id": CHAT, "text": text, "parse_mode": "HTML"},
        timeout=20,
    )
    r.raise_for_status()


if __name__ == "__main__":
    if not (TOKEN and CHAT):
        sys.exit("Missing TELEGRAM_BOT_TOKEN / ADMIN_CHAT_ID secrets")
    for msg in HardwareWatcher().run():
        try:
            send(msg)
        except Exception as e:
            print(f"Telegram send failed: {e}")
        time.sleep(0.5)
