"""The GitHub client, driven against a stubbed transport.

``test_dispatcher`` and ``test_webhook`` stand a fake client in front of the
dispatcher, so the parsing in :mod:`server.github` itself had no coverage.  That
is where the pull request file listing broke: the endpoint answers with a JSON
array, ``_request`` returned ``{}`` for anything that was not a dict, and every
submission was skipped as "does not touch players/<author>/" without a single
test noticing.  These tests call the client.
"""

import json
import unittest
from unittest import mock

from server import github


class StubResponse:
    """The part of ``urlopen``'s result the client uses."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> "StubResponse":
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


def respond(*bodies):
    """Patch ``urlopen`` so consecutive calls answer with ``bodies`` in order."""
    responses = [StubResponse(json.dumps(body).encode("utf-8")) for body in bodies]
    return mock.patch.object(github.urllib.request, "urlopen", side_effect=responses)


def silent(*bodies):
    """Same, but with raw bytes, for the bodies JSON cannot describe."""
    responses = [StubResponse(body) for body in bodies]
    return mock.patch.object(github.urllib.request, "urlopen", side_effect=responses)


def client() -> github.GitHubClient:
    return github.GitHubClient("token", "MasoFod/gomoku-ci-league")


class PullRequestFilesTests(unittest.TestCase):
    def test_a_listing_is_read_as_a_list(self):
        # The regression: /pulls/{n}/files answers with an array, and an array
        # used to come back as the empty dict that is substituted for anything
        # that is not a dict.  The paging loop then reported no files at all.
        with respond(
            [{"filename": "players/MasoFod/main.py"}, {"filename": "README.md"}]
        ):
            paths = client().pull_request_files(14)
        self.assertEqual(paths, ["players/MasoFod/main.py", "README.md"])

    def test_every_page_of_a_long_listing_is_read(self):
        first = [{"filename": f"players/alice/{index}.py"} for index in range(100)]
        with respond(first, [{"filename": "README.md"}]) as urlopen:
            paths = client().pull_request_files(7)
        self.assertEqual(len(paths), 101)
        self.assertEqual(urlopen.call_count, 2)

    def test_paging_stops_on_a_short_page(self):
        # A page under the hundred-item limit is the last one; asking for another
        # would spend a request that always comes back empty.
        with respond([{"filename": "players/alice/main.py"}]) as urlopen:
            paths = client().pull_request_files(7)
        self.assertEqual(paths, ["players/alice/main.py"])
        self.assertEqual(urlopen.call_count, 1)

    def test_a_listing_with_no_files_is_empty(self):
        with respond([]):
            self.assertEqual(client().pull_request_files(7), [])


class RequestTests(unittest.TestCase):
    def test_a_resource_body_is_a_dict(self):
        with respond({"sha": "abc"}):
            document = client()._request("GET", "/repos/o/r/git/ref/heads/main")
        self.assertEqual(document, {"sha": "abc"})

    def test_an_empty_body_is_an_empty_dict(self):
        # A dispatch answers 204 with no body at all, and a caller that looks at
        # the value must not get None.
        with silent(b""):
            self.assertEqual(client()._request("POST", "/dispatches", {}), {})

    def test_a_body_that_is_not_json_is_a_client_error(self):
        with silent(b"<html>maintenance</html>"):
            with self.assertRaises(github.GitHubError):
                client()._request("GET", "/repos/o/r/pulls/1/files")

    def test_dispatching_carries_the_pull_request_number(self):
        with respond({}) as urlopen:
            client().dispatch(14)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertTrue(
            request.full_url.endswith("/actions/workflows/arena.yml/dispatches")
        )
        self.assertEqual(
            json.loads(request.data), {"ref": "main", "inputs": {"pr_number": "14"}}
        )


if __name__ == "__main__":
    unittest.main()
