import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from arena import report


class ReportTests(unittest.TestCase):
    def test_payloads_without_an_opponent_are_not_sent(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - stdlib callback name
                length = int(self.headers["Content-Length"])
                received.append(json.loads(self.rfile.read(length)))
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # keep the test output clean
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        output = io.StringIO()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                result = Path(tmp) / "result.json"
                result.write_text(
                    json.dumps(
                        [
                            {
                                "match_key": "rejected-key",
                                "challenger": "alice",
                                "opponent": None,
                                "status": "rejected",
                            },
                            {
                                "match_key": "ok-key",
                                "challenger": "alice",
                                "opponent": "bob",
                                "status": "ok",
                                "games": [],
                            },
                        ]
                    ),
                    "utf-8",
                )
                with mock.patch.dict(
                    os.environ, {"ARENA_HMAC_KEY": "secret"}, clear=True
                ), contextlib.redirect_stdout(output):
                    code = report.main(
                        [
                            "--result", str(result),
                            "--endpoint",
                            f"http://127.0.0.1:{server.server_port}/api/results",
                        ]
                    )
        finally:
            server.shutdown()
            server.server_close()

        self.assertEqual(code, 0)
        self.assertEqual([payload["match_key"] for payload in received], ["ok-key"])
        self.assertIn("rejected-key: no opponent, not sent", output.getvalue())


class RetryTests(unittest.TestCase):
    """A 403 here comes from the edge, not from the league, so it is retried."""

    def serve(self, statuses):
        seen = []
        queue = list(statuses)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - stdlib callback name
                self.rfile.read(int(self.headers["Content-Length"]))
                seen.append(self.path)
                status = queue.pop(0) if queue else 500
                body = json.dumps({"status": status}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, seen

    def test_a_forbidden_response_is_retried(self):
        server, seen = self.serve([403, 200])
        status, _ = report.post(
            f"http://127.0.0.1:{server.server_port}/api/results", b"{}", {}, delays=(0,)
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(seen), 2)

    def test_an_unauthorised_response_is_final(self):
        # 401 is the league refusing the caller; repeating it cannot help.
        server, seen = self.serve([401])
        status, _ = report.post(
            f"http://127.0.0.1:{server.server_port}/api/results", b"{}", {}, delays=(0,)
        )
        self.assertEqual(status, 401)
        self.assertEqual(len(seen), 1)

    def test_the_edge_token_rides_along_when_configured(self):
        with mock.patch.dict(os.environ, {"ARENA_CI_TOKEN": "ci-secret"}, clear=True):
            headers = report.build_headers(b"{}", None, "hmac-key")
        self.assertEqual(headers["X-Arena-CI"], "ci-secret")
        self.assertEqual(headers["User-Agent"], "gomoku-arena")

    def test_no_edge_token_header_without_the_secret(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            headers = report.build_headers(b"{}", None, None)
        self.assertNotIn("X-Arena-CI", headers)


if __name__ == "__main__":
    unittest.main()
