import unittest

from pydantic import ValidationError

from server.models import ResultPayload


def payload(**overrides):
    base = {
        "match_key": "abc:alice:bob:main",
        "challenger": "alice",
        "opponent": "bob",
        "status": "ok",
        "games": [
            {
                "black": "alice",
                "white": "bob",
                "winner": "black",
                "reason": "five_in_a_row",
                "moves": [{"color": "black", "x": 7, "y": 7}],
            }
        ],
    }
    base.update(overrides)
    return base


class ResultPayloadTests(unittest.TestCase):
    def test_a_real_payload_is_accepted(self):
        model = ResultPayload.model_validate(payload())
        self.assertEqual(model.match_key, "abc:alice:bob:main")
        self.assertEqual(model.variant, "main")
        self.assertEqual(model.score, 0.0)
        self.assertEqual(model.games[0].moves[0].x, 7)

    def test_the_extra_keys_the_workflow_sends_are_ignored(self):
        model = ResultPayload.model_validate(
            payload(schema=1, errors=[], warnings=["w"], base_sha="x", first_color="black")
        )
        self.assertEqual(model.match_key, "abc:alice:bob:main")

    def test_required_fields_are_required(self):
        for field in ("match_key", "challenger", "opponent", "status"):
            with self.subTest(field=field):
                body = payload()
                del body[field]
                with self.assertRaises(ValidationError):
                    ResultPayload.model_validate(body)

    def test_empty_strings_are_not_values(self):
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(payload(status=""))
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(payload(challenger=""))

    def test_a_body_that_is_not_an_object_is_refused(self):
        for body in ([1, 2], "text", 3, None):
            with self.subTest(body=body):
                with self.assertRaises(ValidationError):
                    ResultPayload.model_validate(body)

    def test_a_score_that_is_not_a_number_is_refused(self):
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(payload(score="abc"))

    def test_games_must_be_objects(self):
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(payload(games=["nope"]))
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(payload(games={"a": 1}))

    def test_a_winner_that_is_not_a_side_is_refused(self):
        # "alice" used to be scored as a loss for the challenger without saying
        # so, because the server looks the value up in {black, white}.
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(
                payload(games=[{"black": "alice", "white": "bob", "winner": "alice"}])
            )

    def test_a_draw_has_no_winner(self):
        model = ResultPayload.model_validate(
            payload(games=[{"black": "alice", "white": "bob", "winner": None}])
        )
        self.assertIsNone(model.games[0].winner)

    def test_a_self_match_is_refused(self):
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(payload(opponent="alice"))
        with self.assertRaises(ValidationError):
            ResultPayload.model_validate(payload(opponent="ALICE"))

    def test_an_unknown_variant_is_left_to_the_route(self):
        # The route answers with the list of valid choices, which is a better
        # message than a pydantic literal error.
        model = ResultPayload.model_validate(payload(variant="huge"))
        self.assertEqual(model.variant, "huge")

    def test_the_model_dumps_back_to_a_plain_dict(self):
        dumped = ResultPayload.model_validate(payload()).model_dump()
        self.assertIsInstance(dumped, dict)
        self.assertIsInstance(dumped["games"], list)
        self.assertEqual(dumped["games"][0]["black"], "alice")


if __name__ == "__main__":
    unittest.main()
