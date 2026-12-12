"""GitHub access for the league server.

The server holds a fine-grained personal access token with exactly two
capabilities on the league repository:

* ``actions: write``  - dispatch the match workflow
* ``pull_requests: read`` - look at pull request metadata

Everything else the league knows lives in its own database.  Webhook bodies are
signed by GitHub with a shared secret and are rejected before parsing if the
signature does not match.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.error
import urllib.request
from urllib.parse import quote

API_ROOT = "https://api.github.com"
TIMEOUT_S = 20


class GitHubError(Exception):
    """The API refused the request.

    ``status`` keeps the HTTP code so a caller can tell a missing ref (404,
    create it) from a rejected token (401, give up).
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def verify_delivery(secret: str, body: bytes, header: str | None) -> bool:
    """Check the ``X-Hub-Signature-256`` header GitHub sends with each delivery."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256=") :])


class GitHubClient:
    def __init__(
        self,
        token: str,
        repository: str,
        workflow_file: str = "arena.yml",
        ref: str = "main",
    ) -> None:
        if not token:
            raise ValueError("a GitHub token is required")
        if "/" not in repository:
            raise ValueError("repository must be owner/name")
        self.token = token
        self.repository = repository
        self.workflow_file = workflow_file
        self.ref = ref

    def dispatch(self, pr_number: int) -> None:
        """Ask GitHub to start one match for ``pr_number``."""
        self.dispatch_workflow(self.workflow_file, {"pr_number": str(pr_number)})

    def dispatch_workflow(self, workflow_file: str, inputs: dict | None = None) -> None:
        """Start any workflow of the repository.

        The scheduler uses this for the playoff and masters tournaments, which
        take no inputs.
        """
        payload: dict = {"ref": self.ref}
        if inputs:
            payload["inputs"] = inputs
        try:
            self._request(
                "POST",
                f"/repos/{self.repository}/actions/workflows/{quote(workflow_file)}"
                "/dispatches",
                payload,
            )
        except GitHubError as exc:
            raise GitHubError(f"dispatch failed: {exc}", exc.status) from exc

    def pull_request_files(self, number: int) -> list[str]:
        """Paths a pull request touches, read from the API.

        The webhook payload carries only a count, and the league has to know
        whether the request is a submission at all before it spends a match job
        on it.  Paged because a request may touch more than a hundred files.
        """
        paths: list[str] = []
        for page in range(1, 6):
            batch = self._request(
                "GET",
                f"/repos/{self.repository}/pulls/{number}/files?per_page=100&page={page}",
            )
            if not isinstance(batch, list) or not batch:
                break
            paths.extend(str(item.get("filename", "")) for item in batch)
            if len(batch) < 100:
                break
        return paths

    def put_file(self, path: str, content: str, branch: str, message: str) -> None:
        """Make ``branch`` a single commit whose tree holds only ``path``.

        Used for the rating snapshot.  The branch is *replaced* rather than
        appended to: a snapshot is written after every scored match, and keeping
        one commit per match would grow a history nobody ever reads.  Writing an
        orphan commit (no parents) keeps the branch at one commit forever.

        The whole dance is the Git Data API because a plain contents PUT always
        appends a parent, which is exactly what this avoids.
        """
        blob = self._request(
            "POST",
            f"/repos/{self.repository}/git/blobs",
            {
                "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
                "encoding": "base64",
            },
        )
        tree = self._request(
            "POST",
            f"/repos/{self.repository}/git/trees",
            {
                "tree": [
                    {"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]}
                ]
            },
        )
        commit = self._request(
            "POST",
            f"/repos/{self.repository}/git/commits",
            {"message": message, "tree": tree["sha"], "parents": []},
        )

        # ``git/ref`` (singular) reads one ref, ``git/refs`` (plural) is where a
        # ref is updated or created; the two are not interchangeable.
        ref = f"/repos/{self.repository}/git/ref/heads/{quote(branch)}"
        try:
            self._request("GET", ref)
        except GitHubError as exc:
            if exc.status != 404:
                raise
            # First publish: the branch does not exist yet, so it is created
            # rather than patched.
            self._request(
                "POST",
                f"/repos/{self.repository}/git/refs",
                {"ref": f"refs/heads/{branch}", "sha": commit["sha"]},
            )
        else:
            self._request(
                "PATCH",
                f"/repos/{self.repository}/git/refs/heads/{quote(branch)}",
                {"sha": commit["sha"], "force": True},
            )

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict | list:
        """One API call; ``path`` is absolute under :data:`API_ROOT`.

        The body is returned as parsed, which is a dict for a single resource and
        a list for a collection.  Flattening a list to ``{}`` used to make the
        pull request file listing read as "no files", which silently turned every
        submission into "does not touch players/<author>/".
        """
        request = urllib.request.Request(
            f"{API_ROOT}{path}",
            data=None if payload is None else json.dumps(payload).encode("utf-8"),
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "gomoku-arena",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise GitHubError(
                f"{method} {path} failed: {exc.code} {detail}", exc.code
            ) from exc
        except urllib.error.URLError as exc:
            raise GitHubError(f"{method} {path} unreachable: {exc.reason}") from exc
        if not body:
            return {}
        try:
            document = json.loads(body)
        except ValueError as exc:
            # A 200 that is not JSON (an HTML error page from an intermediary)
            # used to escape as JSONDecodeError and bypass every caller's
            # ``except GitHubError``.
            raise GitHubError(
                f"{method} {path} returned a body that is not JSON"
            ) from exc
        return document
