import json
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

from arena import http

# What Cloudflare's Browser Integrity Check answers to the default
# Python-urllib signature, and what it answered to every path of the league
# before arena.http existed.
BLOCK_BODY = "error code: 1010"


class HttpTests(unittest.TestCase):
    def serve(self, statuses, payload=None, raw=None):
        """A one-shot server that answers each request from ``statuses``."""
        seen = []
        queue = list(statuses)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib callback name
                seen.append(
                    {
                        "path": self.path,
                        "ua": self.headers.get("User-Agent"),
                        "accept": self.headers.get("Accept"),
                    }
                )
                status = queue.pop(0) if queue else 500
                if raw is not None:
                    body = raw.encode("utf-8")
                    content_type = "text/plain"
                else:
                    body = json.dumps(payload if payload is not None else {"ok": True}).encode()
                    content_type = "application/json"
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/api/rankings", seen

    def test_the_request_carries_a_signature_the_edge_accepts(self):
        url, seen = self.serve([200])
        http.get_json(url, delays=())
        self.assertEqual(seen[0]["ua"], http.USER_AGENT)
        # The whole point: never the stdlib default, which the edge blocks.
        self.assertFalse(seen[0]["ua"].lower().startswith("python-urllib"))
        self.assertEqual(seen[0]["accept"], "application/json")

    def test_a_blocked_signature_is_retried(self):
        url, seen = self.serve([403, 200], payload={"players": [{"login": "alice"}]})
        data = http.get_json(url, delays=(0,))
        self.assertEqual(data, {"players": [{"login": "alice"}]})
        self.assertEqual(len(seen), 2)

    def test_a_refusal_from_the_league_is_final(self):
        # 401 is the application refusing the caller; retrying cannot help.
        url, seen = self.serve([401])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            http.get_json(url, delays=(0, 0))
        self.assertEqual(caught.exception.code, 401)
        self.assertEqual(len(seen), 1)

    def test_a_persistent_block_still_raises_after_the_retries(self):
        url, seen = self.serve([403, 403, 403])
        with self.assertRaises(urllib.error.HTTPError):
            http.get_json(url, delays=(0, 0))
        self.assertEqual(len(seen), 3)

    def test_a_non_json_answer_is_a_value_error(self):
        url, _ = self.serve([200], raw=BLOCK_BODY)
        with self.assertRaises(ValueError):
            http.get_json(url, delays=())

    def test_an_unreachable_endpoint_is_an_oserror(self):
        with self.assertRaises(OSError):
            http.get_json("http://127.0.0.1:1/api/rankings", timeout_s=2, delays=())


if __name__ == "__main__":
    unittest.main()
