import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from server.app import create_app
from server.github import GitHubError

ADMIN = "admin-secret"


class FakeClient:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.workflows: list[str] = []
        self.matches: list[int] = []

    def dispatch(self, pr_number: int) -> None:
        self.matches.append(pr_number)

    def dispatch_workflow(self, workflow_file: str, inputs: dict | None = None) -> None:
        if self.fail:
            raise GitHubError("api down")
        self.workflows.append(workflow_file)


class TournamentTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.github = FakeClient()
        self.app = create_app(
            db_path=str(Path(self._tmp.name) / "t.db"),
            oidc=None,
            hmac_secret="unused",
            github=self.github,
            webhook_secret="unused",
            admin_token=ADMIN,
        )
        self.http = TestClient(self.app)

    def tearDown(self):
        self._tmp.cleanup()

    def start(self, kind, client=None):
        return (client or self.http).post(
            f"/api/tournament/{kind}", headers={"X-Arena-Admin": ADMIN}
        )

    def test_playoff_is_started_by_hand(self):
        response = self.start("playoff")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.github.workflows, ["playoff.yml"])

    def test_masters_is_started_by_hand(self):
        response = self.start("masters")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.github.workflows, ["masters.yml"])

    def test_admin_token_is_required(self):
        response = self.http.post("/api/tournament/playoff")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.github.workflows, [])

    def test_unknown_tournament_is_rejected(self):
        response = self.start("swiss")
        self.assertEqual(response.status_code, 404)
        self.assertIn("playoff", response.json()["detail"])
        self.assertEqual(self.github.workflows, [])

    def test_failure_is_reported_and_recorded(self):
        self.github.fail = True
        response = self.start("masters")
        self.assertEqual(response.status_code, 502)
        record = self.http.get("/api/dispatches").json()["dispatches"][0]
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["action"], "masters")

    def test_dispatch_is_logged(self):
        self.start("playoff")
        record = self.http.get("/api/dispatches").json()["dispatches"][0]
        self.assertEqual(record["status"], "dispatched")
        self.assertEqual(record["reason"], "admin")

    def test_no_timer_exists(self):
        # Nothing in the app starts a tournament without an explicit request.
        for path in ("/api/tournament/playoff", "/api/tournament/masters"):
            self.http.post(path, headers={"X-Arena-Admin": ADMIN})
        self.assertEqual(self.github.workflows, ["playoff.yml", "masters.yml"])


if __name__ == "__main__":
    unittest.main()
