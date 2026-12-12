import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from server.app import create_app

SECRET = "hook-secret"
ADMIN = "admin-secret"


class FakeClient:
    def __init__(self):
        self.calls: list[int] = []

    def dispatch(self, pr_number: int) -> None:
        self.calls.append(pr_number)

    def pull_request_files(self, pr_number: int) -> list[str]:
        return ["players/alice/main.py"]


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()


def pull_request_event(action="opened", number=3):
    return {
        "action": action,
        "pull_request": {
            "number": number,
            "draft": False,
            "user": {"login": "alice"},
            "head": {"sha": "deadbeef"},
            "base": {"ref": "main"},
        },
    }


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.github = FakeClient()
        app = create_app(
            db_path=str(Path(self._tmp.name) / "w.db"),
            oidc=None,
            hmac_secret="unused",
            github=self.github,
            webhook_secret=SECRET,
            admin_token=ADMIN,
            default_branch="main",
        )
        self.http = TestClient(app)

    def tearDown(self):
        self._tmp.cleanup()

    def post(self, event: str, payload: dict, signature: str | None = None, delivery="d1"):
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery,
            "X-Hub-Signature-256": signature if signature is not None else sign(body),
        }
        return self.http.post("/api/webhook/github", content=body, headers=headers)

    def test_valid_delivery_dispatches(self):
        response = self.post("pull_request", pull_request_event())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["queued"])
        self.assertEqual(self.github.calls, [3])

    def test_missing_signature_is_rejected(self):
        body = json.dumps(pull_request_event()).encode()
        response = self.http.post(
            "/api/webhook/github",
            content=body,
            headers={"X-GitHub-Event": "pull_request", "Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.github.calls, [])

    def test_wrong_signature_is_rejected(self):
        response = self.post("pull_request", pull_request_event(), signature="sha256=deadbeef")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.github.calls, [])

    def test_ping_is_answered(self):
        response = self.post("ping", {"zen": "keep it simple"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["pong"])

    def test_unrelated_event_is_ignored(self):
        response = self.post("issues", {"action": "opened"})
        self.assertEqual(response.json()["ignored"], "issues")
        self.assertEqual(self.github.calls, [])

    def test_draft_is_skipped_end_to_end(self):
        event = pull_request_event()
        event["pull_request"]["draft"] = True
        response = self.post("pull_request", event)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.github.calls, [])
        self.assertEqual(self.http.get("/api/dispatches").json()["dispatches"][0]["status"], "skipped")

    def test_manual_dispatch_requires_admin_token(self):
        self.assertEqual(self.http.post("/api/dispatch/9").status_code, 401)
        response = self.http.post("/api/dispatch/9", headers={"X-Arena-Admin": ADMIN})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.github.calls, [9])

    def test_webhook_without_github_token_returns_503(self):
        app = create_app(
            db_path=str(Path(self._tmp.name) / "n.db"),
            oidc=None,
            hmac_secret="unused",
            github=None,
            webhook_secret=SECRET,
            admin_token=ADMIN,
        )
        http = TestClient(app)
        body = json.dumps(pull_request_event()).encode()
        response = http.post(
            "/api/webhook/github",
            content=body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-Hub-Signature-256": sign(body),
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
