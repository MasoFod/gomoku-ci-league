"""Ship a match result to the league server.

Runs inside the ``workflow_run`` job, which is the only place allowed to hold
secrets.  It reads a JSON file produced by an unprivileged job and never touches
submitted code.

Authentication, in order of preference:

* GitHub OIDC: a short-lived token minted for this run, sent as a bearer token
  and validated server-side against the repository and workflow claims.
* HMAC: ``ARENA_HMAC_KEY`` signs ``<timestamp>.<body>`` so the server can check
  both integrity and freshness.  Used as a fallback and for local development.

    python -m arena.report --result result.json --endpoint http://localhost:8000/api/results
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_AUDIENCE = "gomoku-league"
TIMEOUT_S = 20


def fetch_oidc_token(audience: str) -> str | None:
    """Mint a GitHub OIDC token, or return None when not running in Actions."""
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not bearer:
        return None
    separator = "&" if "?" in url else "?"
    request = urllib.request.Request(
        f"{url}{separator}audience={audience}",
        headers={"Authorization": f"bearer {bearer}"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        return json.load(response)["value"]


def sign(key: str, body: bytes, timestamp: str) -> str:
    message = f"{timestamp}.".encode("utf-8") + body
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def build_headers(body: bytes, oidc_token: str | None, hmac_key: str | None) -> dict:
    headers = {"Content-Type": "application/json", "User-Agent": "gomoku-arena"}
    if oidc_token:
        headers["Authorization"] = f"Bearer {oidc_token}"
    if hmac_key:
        timestamp = str(int(time.time()))
        headers["X-Arena-Timestamp"] = timestamp
        headers["X-Arena-Signature"] = sign(hmac_key, body, timestamp)
    return headers


def post(endpoint: str, body: bytes, headers: dict) -> tuple[int, str]:
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena.report", description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--endpoint", required=True, help="full URL of /api/results")
    parser.add_argument("--audience", default=DEFAULT_AUDIENCE)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    data = json.loads(args.result.read_text("utf-8"))
    payloads = data if isinstance(data, list) else [data]
    oidc_token = fetch_oidc_token(args.audience)
    hmac_key = os.environ.get("ARENA_HMAC_KEY") or None

    if oidc_token is None and hmac_key is None:
        print("no OIDC token and no ARENA_HMAC_KEY: refusing to send", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"would POST {len(payloads)} result(s) to {args.endpoint}")
        print(f"  oidc={'yes' if oidc_token else 'no'} hmac={'yes' if hmac_key else 'no'}")
        print(json.dumps(payloads, indent=2, ensure_ascii=False)[:2000])
        return 0

    failures = 0
    for payload in payloads:
        key = payload.get("match_key", "?")
        if not payload.get("opponent"):
            # Validation rejections and a variant with no registered opponent
            # have nothing for the server to score.  The workflow still needs
            # the payload for its PR comment and merge decision, so skipping it
            # here keeps the report job successful instead of a 422.
            print(f"{key}: no opponent, not sent")
            continue

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, text = post(args.endpoint, body, build_headers(body, oidc_token, hmac_key))
        if status == 409:
            print(f"{key}: already recorded (idempotent)")
        elif status >= 400:
            failures += 1
            print(f"{key}: server responded {status}: {text[:300]}")
        else:
            print(f"{key}: recorded ({status})")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
