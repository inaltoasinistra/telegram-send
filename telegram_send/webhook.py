import asyncio
import html
import json
import logging
import signal
from collections.abc import Awaitable, Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event
from types import FrameType
from typing import Any


MAX_WEBHOOK_BODY_SIZE = 1024 * 1024


class WebhookHTTPServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler]) -> None:
        self.started = Event()
        super().__init__(address, handler)

    def service_actions(self) -> None:
        self.started.set()
        super().service_actions()


def format_webhook_address(host: str, port: int) -> str:
    formatted_host = f"[{host}]" if ":" in host else host
    return f"{formatted_host}:{port}"


def format_webhook_start_error(host: str, port: int, error: OSError) -> str:
    address = format_webhook_address(host, port)
    return f"Could not start webhook server on {address}: {error}"


def format_gotify_message(title: str, message: str) -> str:
    escaped_title = html.escape(title)
    escaped_message = html.escape(message)
    return f"<b>{escaped_title}</b>\n{escaped_message}" if title else escaped_message


def create_webhook_server(
    host: str,
    port: int,
    send_message: Callable[[str], Awaitable[None]],
) -> WebhookHTTPServer:
    class GotifyWebhookHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.headers.get_content_type() != "application/json":
                self.respond(415, b"Expected application/json")
                return

            try:
                body_size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self.respond(400, b"Invalid Content-Length")
                return

            if body_size < 0:
                self.respond(400, b"Invalid Content-Length")
                return
            if body_size > MAX_WEBHOOK_BODY_SIZE:
                self.respond(413, b"Request body too large")
                return

            try:
                payload: Any = json.loads(self.rfile.read(body_size))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self.respond(400, b"Invalid JSON")
                return

            if not isinstance(payload, dict):
                self.respond(400, b"Expected a JSON object")
                return

            title = payload.get("title")
            message = payload.get("message")
            if not isinstance(title, str) or not isinstance(message, str):
                self.respond(400, b"Expected string fields: title and message")
                return

            try:
                async def forward_message() -> None:
                    await send_message(format_gotify_message(title, message))

                asyncio.run(forward_message())
            except Exception:
                logging.getLogger(__name__).exception("Could not forward webhook notification to Telegram")
                self.respond(502, b"Could not send notification to Telegram")
                return

            self.respond(200, b"Notification sent")

        def log_message(self, format: str, *args: object) -> None:
            return

        def respond(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return WebhookHTTPServer((host, port), GotifyWebhookHandler)


async def serve_webhook_server(server: WebhookHTTPServer, on_started: Callable[[], None]) -> None:
    loop = asyncio.get_running_loop()
    stop_requested = asyncio.Event()
    previous_handler = signal.getsignal(signal.SIGINT)

    def handle_interrupt(_signal_number: int, _frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(stop_requested.set)

    signal.signal(signal.SIGINT, handle_interrupt)
    serve_task = asyncio.create_task(asyncio.to_thread(server.serve_forever, 0.1))
    try:
        await asyncio.to_thread(server.started.wait)
        on_started()
        await stop_requested.wait()
    finally:
        try:
            await asyncio.to_thread(server.started.wait)
            await asyncio.to_thread(server.shutdown)
            await serve_task
        finally:
            signal.signal(signal.SIGINT, previous_handler)
