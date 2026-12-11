import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from server.app import create_app
from server.db import Database
from server.github import GitHubError
from server.snapshot import SNAPSHOT_BRANCH, SNAPSHOT_PATH, build, publish_safely

SECRET = "test-secret"


def signed_headers(body: bytes) -> dict:
    timestamp = str(int(time.time()))
    message = f"{timestamp}.".encode("utf-8") + body
    return {
        "Content-Type": "application/json",
        "X-Arena-Timestamp": timestamp,
        "X-Arena-Signature": hmac.new(
            SECRET.encode("utf-8"), message, hashlib.sha256
        ).hexdigest(),
    }


def result_payload(key: str = "m1", status: str = "ok") -> dict:
    return {
        "match_key": key,
        "kind": "daily",
        "pr_number": 1,
        "challenger": "Alice",
        "opponent": "bob",
        "score": 1.0,
        "status": status,
        "games": [
            {
                "black": "Alice",
                "white": "bob",
                "winner": "black",
                "reason": "five",
                "moves": [],
            }
        ],
    }


class FakeClient:
    """Stands in for GitHubClient; records what would have been pushed."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.files: list[dict] = []

    def put_file(self, path: str, content: str, branch: str, message: str) -> None:
        if self.fail:
            raise GitHubError("snapshot refused", 403)
        self.files.append(
            {"path": path, "content": content, "branch": branch, "message": message}
        )


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self._tmp.name) / "snap.db"))

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_carries_every_ladder_and_keeps_the_login_case(self):
        self.db.record(result_payload())
        payload = build(self.db)
        self.assertEqual(payload["schema"], 1)
        ladder = payload["variants"]["main"]
        # Case is preserved: a roster entry becomes a directory name.
        self.assertIn("Alice", ladder)
        self.assertIn("bob", ladder)
        self.assertGreater(ladder["Alice"]["rating"], ladder["bob"]["rating"])
        self.assertEqual(ladder["Alice"]["games"], 1)
        self.assertEqual(payload["variants"]["big"], {})

    def test_publish_writes_the_snapshot_as_json(self):
        self.db.record(result_payload())
        client = FakeClient()
        publish_safely(self.db, client)
        self.assertEqual(len(client.files), 1)
        written = client.files[0]
        self.assertEqual(written["path"], SNAPSHOT_PATH)
        self.assertEqual(written["branch"], SNAPSHOT_BRANCH)
        # The workflow parses this file, so it has to survive a round trip.
        parsed = json.loads(written["content"])
        self.assertEqual(set(parsed["variants"]), {"main", "big", "renju", "big_renju"})

    def test_a_failed_publish_does_not_raise(self):
        # It runs as a background task behind an already accepted result.
        publish_safely(self.db, FakeClient(fail=True))

    def test_a_scored_result_publishes_a_snapshot(self):
        client = FakeClient()
        app = create_app(
            db_path=str(Path(self._tmp.name) / "app.db"),
            hmac_secret=SECRET,
            github=client,
        )
        body = json.dumps(result_payload()).encode()
        response = TestClient(app).post(
            "/api/results", content=body, headers=signed_headers(body)
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["scored"])
        # TestClient runs background tasks before returning, so the file is there.
        self.assertEqual(len(client.files), 1)

    def test_an_unscored_result_publishes_nothing(self):
        client = FakeClient()
        app = create_app(
            db_path=str(Path(self._tmp.name) / "app.db"),
            hmac_secret=SECRET,
            github=client,
        )
        body = json.dumps(result_payload(status="infra")).encode()
        response = TestClient(app).post(
            "/api/results", content=body, headers=signed_headers(body)
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["scored"])
        self.assertEqual(client.files, [], "no rating moved, so nothing to publish")


if __name__ == "__main__":
    unittest.main()
