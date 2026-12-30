import asyncio
import http.client
import os
import signal
import socket
import threading
import unittest

from telegram_send.webhook import (
    create_webhook_server,
    format_gotify_message,
    format_webhook_address,
    format_webhook_start_error,
    serve_webhook_server,
)


class TestGotifyWebhook(unittest.TestCase):
    def test_format_webhook_address(self) -> None:
        self.assertEqual(format_webhook_address("127.0.0.1", 58473), "127.0.0.1:58473")
        self.assertEqual(format_webhook_address("::1", 58473), "[::1]:58473")

    def test_format_webhook_start_error_includes_bind_address(self) -> None:
        message = format_webhook_start_error("127.0.0.1", 58473, OSError(98, "Address already in use"))

        self.assertEqual(
            message,
            "Could not start webhook server on 127.0.0.1:58473: [Errno 98] Address already in use",
        )

    def test_format_escapes_title_and_message(self) -> None:
        formatted = format_gotify_message("<title>", "message & details")

        self.assertEqual(formatted, "<b>&lt;title&gt;</b>\nmessage &amp; details")

    def test_post_sends_gotify_message(self) -> None:
        received_messages: list[str] = []

        async def receive_message(message: str) -> None:
            received_messages.append(message)

        server = create_webhook_server("127.0.0.1", 0, receive_message)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            connection.request(
                "POST",
                "/",
                body=b'{"title":"Download complete","message":"example.iso"}',
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            response_body = response.read()
            connection.close()

            self.assertEqual(response.status, 200)
            self.assertEqual(response_body, b"Notification sent")
            self.assertEqual(received_messages, ["<b>Download complete</b>\nexample.iso"])
        finally:
            server.shutdown()
            server_thread.join()
            server.server_close()

    def test_post_rejects_non_string_fields(self) -> None:
        async def receive_message(_message: str) -> None:
            raise AssertionError("Invalid payload must not be forwarded")

        server = create_webhook_server("127.0.0.1", 0, receive_message)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            connection.request(
                "POST",
                "/",
                body=b'{"title":"Download complete","message":42}',
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            response_body = response.read()
            connection.close()

            self.assertEqual(response.status, 400)
            self.assertEqual(response_body, b"Expected string fields: title and message")
        finally:
            server.shutdown()
            server_thread.join()
            server.server_close()

    def test_post_returns_bad_gateway_when_telegram_send_fails(self) -> None:
        async def fail_to_send(_message: str) -> None:
            raise RuntimeError("Telegram API unavailable")

        server = create_webhook_server("127.0.0.1", 0, fail_to_send)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            with self.assertLogs("telegram_send.webhook", level="ERROR") as captured_logs:
                connection.request(
                    "POST",
                    "/",
                    body=b'{"title":"Download complete","message":"example.iso"}',
                    headers={"Content-Type": "application/json"},
                )
                response = connection.getresponse()
                response_body = response.read()
            connection.close()

            self.assertEqual(response.status, 502)
            self.assertEqual(response_body, b"Could not send notification to Telegram")
            self.assertIn("Telegram API unavailable", captured_logs.output[0])
        finally:
            server.shutdown()
            server_thread.join()
            server.server_close()

    def test_server_stops_after_single_sigint(self) -> None:
        async def receive_message(_message: str) -> None:
            return

        server = create_webhook_server("127.0.0.1", 0, receive_message)
        server_started = threading.Event()

        async def interrupt_server() -> None:
            serve_task = asyncio.create_task(serve_webhook_server(server, server_started.set))
            self.assertTrue(await asyncio.to_thread(server_started.wait, 1))
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.wait_for(serve_task, timeout=1)

        try:
            asyncio.run(interrupt_server())
        finally:
            server.server_close()

        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", server.server_port), timeout=0.1)
