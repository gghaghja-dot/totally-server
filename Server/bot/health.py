# bot/health.py — минимальный HTTP health-check для Render Web Service.
#
# Зачем: Render Free Web Service ОБЯЗАН слушать 0.0.0.0:$PORT, иначе деплой падает
# с "No open ports detected". Бот работает на long polling (входящие соединения ему
# не нужны), поэтому поднимаем рядом заглушку: GET / и GET /health -> 200 "OK".
# Сервер крутится в daemon-потоке и polling никак не затрагивает.

from __future__ import annotations

import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("totally-bot.health")

HOST = "0.0.0.0"
DEFAULT_PORT = 10000


def port_from_env() -> int:
    """Порт из env PORT (Render задаёт его сам); по умолчанию 10000."""
    raw = os.getenv("PORT", "").strip()
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_PORT
    return port if 1 <= port <= 65535 else DEFAULT_PORT


class _Handler(BaseHTTPRequestHandler):
    server_version = "TotallyHealth/1.0"
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, body: bytes, head_only: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _route(self, head_only: bool = False) -> None:
        path = (self.path or "/").split("?", 1)[0].rstrip("/") or "/"
        if path in ("/", "/health"):
            self._send(200, b"OK", head_only=head_only)
        else:
            self._send(404, b"not found", head_only=head_only)

    def do_GET(self) -> None:  # noqa: N802
        self._route()

    def do_HEAD(self) -> None:  # noqa: N802
        self._route(head_only=True)

    def log_message(self, fmt: str, *args) -> None:  # не засоряем логи Render
        log.debug("health %s: %s", self.address_string(), fmt % args)


def start(host: str = HOST, port: int | None = None) -> ThreadingHTTPServer | None:
    """Запустить health-сервер в daemon-потоке.

    Возвращает сервер (для stop()) или None, если порт занять не удалось —
    в этом случае бот продолжает работать на polling без health-check.
    """
    if port is None:
        port = port_from_env()
    try:
        srv = ThreadingHTTPServer((host, port), _Handler)
    except OSError as e:
        log.error("health: не удалось занять %s:%s (%s) — polling продолжится без health-check", host, port, e)
        return None
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, name="health-http", kwargs={"poll_interval": 0.5}, daemon=True)
    t.start()
    log.info("health-check слушает http://%s:%s (GET /, GET /health -> 200 OK)", host, port)
    return srv


def stop(srv: ThreadingHTTPServer | None) -> None:
    if srv is None:
        return
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:  # noqa: BLE001
        pass
