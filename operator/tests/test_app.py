import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from server.app import MAX_BODY_BYTES, create_app
from server.limits import RateLimiter

SECRET = "test-secret"


def sign(key: str, body: bytes, timestamp: str) -> str:
    """Mirror of the client-side HMAC construction, kept local on purpose.

    The operator tree must not import anything from the public tree: the two
    are separate repositories with separate lifecycles.
    """
    message = f"{timestamp}.".encode("utf-8") + body
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def result_payload(key="m1"):
    return {
        "match_key": key,
        "kind": "daily",
        "pr_number": 1,
        "challenger": "alice",
        "opponent": "bob",
        "score": 1.0,
        "status": "ok",
        "games": [
            {"black": "alice", "white": "bob", "winner": "black", "reason": "five", "moves": []}
        ],
    }


def signed_headers(body: bytes, secret: str = SECRET) -> dict:
    timestamp = str(int(time.time()))
    return {
        "Content-Type": "application/json",
        "X-Arena-Timestamp": timestamp,
        "X-Arena-Signature": sign(secret, body, timestamp),
    }


class AppTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.app = create_app(
            db_path=str(Path(self._tmp.name) / "app.db"),
            oidc=None,
            hmac_secret=SECRET,
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self._tmp.cleanup()

    def post(self, payload, headers):
        return self.client.post(
            "/api/results", content=json.dumps(payload), headers=headers
        )

    def test_unsigned_submission_is_rejected(self):
        response = self.post(result_payload(), {"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 401)

    def test_bad_signature_is_rejected(self):
        body = json.dumps(result_payload()).encode()
        headers = signed_headers(body, "wrong-secret")
        response = self.client.post("/api/results", content=body, headers=headers)
        self.assertEqual(response.status_code, 401)

    def test_stale_timestamp_is_rejected(self):
        body = json.dumps(result_payload()).encode()
        timestamp = str(int(time.time()) - 10_000)
        headers = {
            "Content-Type": "application/json",
            "X-Arena-Timestamp": timestamp,
            "X-Arena-Signature": sign(SECRET, body, timestamp),
        }
        self.assertEqual(self.client.post("/api/results", content=body, headers=headers).status_code, 401)

    def test_signed_submission_is_recorded(self):
        body = json.dumps(result_payload()).encode()
        response = self.client.post("/api/results", content=body, headers=signed_headers(body))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["authenticated_as"], "hmac")
        self.assertTrue(payload["scored"])

        rankings = self.client.get("/api/rankings").json()["players"]
        self.assertEqual({p["login"] for p in rankings}, {"alice", "bob"})

    def test_duplicate_submission_returns_409(self):
        body = json.dumps(result_payload()).encode()
        headers = signed_headers(body)
        self.assertEqual(self.client.post("/api/results", content=body, headers=headers).status_code, 200)
        self.assertEqual(self.client.post("/api/results", content=body, headers=headers).status_code, 409)

    def test_missing_fields_are_rejected(self):
        body = json.dumps({"match_key": "m9"}).encode()
        response = self.client.post("/api/results", content=body, headers=signed_headers(body))
        self.assertEqual(response.status_code, 422)

    def test_a_body_that_is_not_an_object_is_a_422_not_a_500(self):
        for document in ([1, 2], "text", 7):
            body = json.dumps(document).encode()
            with self.subTest(document=document):
                response = self.client.post(
                    "/api/results", content=body, headers=signed_headers(body)
                )
                self.assertEqual(response.status_code, 422)

    def test_a_malformed_game_is_a_422(self):
        cases = [
            {"score": "abc"},
            {"games": ["nope"]},
            {"games": [{"black": "alice", "white": "bob", "winner": "alice"}]},
        ]
        for index, override in enumerate(cases):
            body = json.dumps({**result_payload(f"bad{index}"), **override}).encode()
            with self.subTest(override=override):
                response = self.client.post(
                    "/api/results", content=body, headers=signed_headers(body)
                )
                self.assertEqual(response.status_code, 422)

    def test_a_self_match_is_refused(self):
        body = json.dumps({**result_payload("self"), "opponent": "alice"}).encode()
        response = self.client.post("/api/results", content=body, headers=signed_headers(body))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/rankings").json()["players"], [])

    def test_healthz_reports_which_write_paths_work(self):
        ready = self.client.get("/healthz").json()["ready"]
        self.assertIs(ready["hmac"], True)
        self.assertIs(ready["oidc"], False)
        self.assertIs(ready["dispatcher"], False)
        self.assertEqual(self.client.get("/readyz").json(), {"ok": True})

    def test_pages_carry_the_security_headers(self):
        response = self.client.get("/")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertIn("default-src 'none'", response.headers["content-security-policy"])

    def test_the_swagger_page_is_not_held_to_the_page_policy(self):
        # Swagger UI is a third-party bundle and would be blank under it.
        response = self.client.get("/api/docs")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("content-security-policy", response.headers)

    def test_oversized_body_is_rejected_before_it_is_buffered(self):
        body = b"x" * (MAX_BODY_BYTES + 1)
        response = self.client.post(
            "/api/results", content=body, headers={"Content-Type": "application/json"}
        )
        self.assertEqual(response.status_code, 413)

    def test_oversized_body_without_a_length_is_rejected(self):
        def chunks():
            for _ in range(3):
                yield b"x" * (MAX_BODY_BYTES // 2)

        response = self.client.post(
            "/api/results", content=chunks(), headers={"Content-Type": "application/json"}
        )
        self.assertEqual(response.status_code, 413)

    def test_leaderboard_page_renders(self):
        body = json.dumps(result_payload()).encode()
        self.client.post("/api/results", content=body, headers=signed_headers(body))
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("alice", page.text)
        self.assertIn("五子棋 CI 联赛", page.text)

    def test_page_links_to_the_repository_and_the_author(self):
        page = self.client.get("/")
        self.assertIn("https://github.com/MasoFod/gomoku-ci-league", page.text)
        self.assertIn("https://masofod.top", page.text)

    def test_pages_are_chinese_by_default(self):
        page = self.client.get("/")
        self.assertIn('lang="zh-CN"', page.text)
        self.assertIn("排行榜", page.text)
        self.assertNotIn("Leaderboard", page.text)

    def test_english_is_available_on_every_page(self):
        self.record_one_match()
        page = self.client.get("/?lang=en")
        self.assertIn('lang="en"', page.text)
        self.assertIn("Gomoku CI League", page.text)
        self.assertIn("Leaderboard", page.text)
        card = self.client.get("/player/alice?lang=en")
        self.assertEqual(card.status_code, 200)
        self.assertIn("Ladders", card.text)
        self.assertIn("No such player", self.client.get("/player/nobody?lang=en").text)
        # An unknown language falls back to the default instead of 422-ing.
        self.assertEqual(self.client.get("/?lang=xx").status_code, 200)
        self.assertIn("排行榜", self.client.get("/?lang=xx").text)

    def test_english_survives_the_tabs_the_cards_and_the_search_box(self):
        self.record_one_match()
        page = self.client.get("/?lang=en").text
        self.assertIn("/?variant=big&amp;lang=en", page)
        self.assertIn("/player/alice?variant=main&amp;lang=en", page)
        self.assertIn("name='lang' value='en'", page)
        card = self.client.get("/player/alice?lang=en").text
        self.assertIn("/player/bob?lang=en", card)
        self.assertIn("/?lang=en", card)  # the back link keeps the language

    def test_search_redirect_keeps_the_language(self):
        response = self.client.get(
            "/player", params={"login": "alice", "lang": "en"}, follow_redirects=False
        )
        self.assertEqual(response.headers["location"], "/player/alice?lang=en")

    def test_rankings_are_per_variant(self):
        body = json.dumps(result_payload()).encode()
        self.client.post("/api/results", content=body, headers=signed_headers(body))
        main_board = self.client.get("/api/rankings").json()
        self.assertEqual(main_board["variant"], "main")
        self.assertEqual({p["login"] for p in main_board["players"]}, {"alice", "bob"})
        self.assertEqual(self.client.get("/api/rankings?variant=big").json()["players"], [])

    def test_unknown_variant_is_refused(self):
        self.assertEqual(self.client.get("/api/rankings?variant=huge").status_code, 422)
        body = json.dumps({**result_payload("m2"), "variant": "huge"}).encode()
        response = self.client.post("/api/results", content=body, headers=signed_headers(body))
        self.assertEqual(response.status_code, 422)

    def test_the_page_switches_ladders(self):
        body = json.dumps(result_payload()).encode()
        self.client.post("/api/results", content=body, headers=signed_headers(body))
        page = self.client.get("/?variant=main")
        self.assertIn("15x15", page.text)
        self.assertIn("20x20", page.text)  # the board tabs are all rendered
        self.assertIn("alice", page.text)
        self.assertNotIn("alice", self.client.get("/?variant=big").text)

    def record_one_match(self):
        body = json.dumps(result_payload()).encode()
        self.client.post("/api/results", content=body, headers=signed_headers(body))

    def test_player_endpoint_describes_one_player(self):
        self.record_one_match()
        response = self.client.get("/api/players/alice")
        self.assertEqual(response.status_code, 200)
        profile = response.json()
        self.assertEqual(profile["login"], "alice")
        self.assertEqual(profile["variant"], "main")
        self.assertEqual(profile["player"]["rank"], 1)
        self.assertEqual([b["variant"] for b in profile["boards"]], ["main"])
        self.assertEqual(len(profile["matches"]), 1)

    def test_player_endpoint_is_empty_on_the_other_ladder(self):
        self.record_one_match()
        profile = self.client.get("/api/players/alice?variant=big").json()
        self.assertIsNone(profile["player"], "no rating pool for this board")
        self.assertEqual([b["variant"] for b in profile["boards"]], ["main"])
        self.assertEqual(profile["matches"], [])

    def test_unknown_player_is_a_404(self):
        self.assertEqual(self.client.get("/api/players/nobody").status_code, 404)
        self.assertEqual(
            self.client.get("/api/players/nobody?variant=huge").status_code, 422
        )

    def test_leaderboard_links_to_the_player_card(self):
        self.record_one_match()
        page = self.client.get("/")
        self.assertIn("/player/alice", page.text)

    def test_player_page_renders(self):
        self.record_one_match()
        page = self.client.get("/player/alice")
        self.assertEqual(page.status_code, 200)
        self.assertIn("alice", page.text)
        self.assertIn("bob", page.text)  # the opponent is named
        self.assertIn("赛项", page.text)
        self.assertIn("/player/bob", page.text)

    def test_player_page_tolerates_an_unknown_board(self):
        self.record_one_match()
        self.assertEqual(self.client.get("/player/alice?variant=huge").status_code, 200)

    def test_unknown_player_page_is_a_404(self):
        response = self.client.get("/player/nobody")
        self.assertEqual(response.status_code, 404)
        self.assertIn("nobody", response.text)

    def test_search_box_redirects_to_the_card(self):
        response = self.client.get(
            "/player", params={"login": " alice "}, follow_redirects=False
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/player/alice")
        empty = self.client.get("/player", follow_redirects=False)
        self.assertEqual(empty.headers["location"], "/")


class RateLimitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.client = TestClient(
            create_app(
                db_path=str(Path(self._tmp.name) / "limited.db"),
                hmac_secret=SECRET,
                limiter=RateLimiter(write_limit=1, read_limit=100),
            )
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_second_write_in_the_window_is_refused(self):
        body = json.dumps(result_payload("r1")).encode()
        first = self.client.post("/api/results", content=body, headers=signed_headers(body))
        self.assertEqual(first.status_code, 200)
        second = self.client.post(
            "/api/results", content=json.dumps(result_payload("r2")), headers=signed_headers(body)
        )
        self.assertEqual(second.status_code, 429)
        self.assertIn("retry-after", second.headers)

    def test_reads_have_their_own_budget(self):
        self.assertEqual(self.client.get("/api/rankings").status_code, 200)


class WebhookRepositoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.app = create_app(
            db_path=str(Path(self._tmp.name) / "hook.db"),
            webhook_secret=SECRET,
            repository="owner/league",
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self._tmp.cleanup()

    def post(self, payload, event="pull_request"):
        body = json.dumps(payload).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        return self.client.post(
            "/api/webhook/github",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": event,
                "X-Hub-Signature-256": f"sha256={signature}",
                "X-GitHub-Delivery": f"d-{timestamp}",
            },
        )

    def test_a_delivery_for_another_repository_is_refused(self):
        response = self.post({"repository": {"full_name": "someone/else"}})
        self.assertEqual(response.status_code, 403)

    def test_a_delivery_for_this_repository_is_accepted(self):
        response = self.post({"repository": {"full_name": "owner/league"}})
        self.assertEqual(response.status_code, 503, "no GitHub token is configured")

    def test_a_ping_is_answered(self):
        response = self.post({"zen": "hi"}, event="ping")
        self.assertEqual(response.json(), {"ok": True, "pong": True})


if __name__ == "__main__":
    unittest.main()
