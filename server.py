"""
Точка входа для облачного хостинга (Render и подобные).

Поднимает:
1. HTTP-сервер на $PORT — нужен, чтобы Render считал сервис живым.
2. Периодический self-ping, чтобы бесплатный инстанс не засыпал.
3. Сам Telegram-бот (long polling) в основном потоке.

Важно: бесплатные веб-сервисы Render засыпают после ~15 минут без входящих
HTTP-запросов. Long polling Telegram идёт исходящими запросами и активностью
не считается, поэтому сервис нужно «будить» запросами к /health.
"""
import asyncio
import logging
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.getenv("PORT", "10000"))
# Публичный адрес сервиса: Render сам подставляет RENDER_EXTERNAL_URL,
# но на всякий случай поддерживаем явный SELF_PING_URL/SELF_URL.
PUBLIC_URL = (
    os.getenv("SELF_PING_URL")
    or os.getenv("RENDER_EXTERNAL_URL")
    or os.getenv("SELF_URL")
    or "https://nail-salon-bot-hg9q.onrender.com"
).rstrip("/")

# Пингуем чаще, чем Render успевает усыпить сервис (порог — 15 минут).
PING_INTERVAL_SECONDS = int(os.getenv("KEEPALIVE_INTERVAL_SECONDS", "240"))

log = logging.getLogger(__name__)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def log_message(self, *args):
        # Не засоряем логи health-проверками
        pass


def _serve_health() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    log.info("HTTP health-сервер слушает порт %s", PORT)
    server.serve_forever()


def _ping_once(url: str) -> None:
    with urllib.request.urlopen(url, timeout=60) as response:
        response.read()


def _keep_awake() -> None:
    """Пингует собственный публичный адрес, чтобы Render не усыплял сервис."""
    url = PUBLIC_URL + "/health"
    log.info("Keep-alive включён: %s (каждые %s сек)", url, PING_INTERVAL_SECONDS)

    # Первый пинг — почти сразу после старта, чтобы не терять время.
    time.sleep(30)
    failures = 0
    success_logged = False
    while True:
        try:
            _ping_once(url)
            if failures:
                log.info("Keep-alive снова в порядке после %d неудач", failures)
            elif not success_logged:
                log.info("Keep-alive: первый пинг успешен")
                success_logged = True
            failures = 0
        except Exception as e:
            failures += 1
            # Логируем не каждую неудачу, чтобы не засорять лог.
            if failures == 1 or failures % 10 == 0:
                log.warning("Keep-alive пинг не удался (%d подряд): %s", failures, e)
        time.sleep(PING_INTERVAL_SECONDS)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    threading.Thread(target=_serve_health, daemon=True, name="health-server").start()
    threading.Thread(target=_keep_awake, daemon=True, name="keep-alive").start()

    from bot import main as bot_main

    asyncio.run(bot_main())


if __name__ == "__main__":
    main()
