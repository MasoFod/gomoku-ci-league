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

import hashlib
import hmac
import json
import urllib.error
import urllib.request

API_ROOT = "https://api.github.com"
TIMEOUT_S = 20


class GitHubError(Exception):
    """The API refused the request."""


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
        url = (
            f"{API_ROOT}/repos/{self.repository}"
            f"/actions/workflows/{workflow_file}/dispatches"
        )
        payload: dict = {"ref": self.ref}
        if inputs:
            payload["inputs"] = inputs
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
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
                if response.status not in (200, 201, 204):
                    raise GitHubError(f"dispatch returned {response.status}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise GitHubError(f"dispatch failed: {exc.code} {detail}") from exc
        except urllib.error.URLError as exc:
            raise GitHubError(f"dispatch unreachable: {exc.reason}") from exc
