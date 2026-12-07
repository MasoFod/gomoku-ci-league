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


if __name__ == "__main__":
    unittest.main()
