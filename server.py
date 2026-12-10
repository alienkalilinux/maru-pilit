"""
Точка входа для облачного хостинга (Render и подобные).

Поднимает:
1. HTTP-сервер на $PORT — нужен, чтобы Render считал сервис живым.
2. Периодический self-ping, чтобы бесплатный инстанс не засыпал.
3. Сам Telegram-бот (long polling) в основном потоке.
"""
import asyncio
import logging
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.getenv("PORT", "10000"))
log = logging.getLogger(__name__)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, *args):
        # Не засоряем логи health-проверками
        pass


def _serve_health() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    log.info("HTTP health-сервер слушает порт %s", PORT)
    server.serve_forever()


def _keep_awake() -> None:
    """Пингует собственный публичный адрес, чтобы Render не усыплял сервис."""
    base = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("SELF_URL")
    if not base:
        return
    url = base.rstrip("/") + "/health"
    while True:
        time.sleep(300)
        try:
            urllib.request.urlopen(url, timeout=30).read()
        except Exception:
            pass


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    threading.Thread(target=_serve_health, daemon=True).start()
    threading.Thread(target=_keep_awake, daemon=True).start()

    from bot import main as bot_main

    asyncio.run(bot_main())


if __name__ == "__main__":
    main()
