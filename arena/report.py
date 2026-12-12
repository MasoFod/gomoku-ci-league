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

# The endpoint answers 401 when it refuses a caller; a 403 therefore comes from
# something in front of it -- a bot rule, a rate limit, a restarting proxy -- and
# is worth another attempt.  Status 0 stands for "could not connect at all".
RETRY_STATUS = frozenset({0, 403, 408, 429, 500, 502, 503, 504})
RETRY_DELAYS_S = (2.0, 5.0, 10.0)


def fetch_oidc_token(audience: str) -> str | None:
    """Mint a GitHub OIDC token, or return None when it is not available.

    None is returned for every failure, not only for "not running in Actions":
    the caller falls back to HMAC, and a minting endpoint that is briefly down
    must not turn into a traceback that loses an already-played result.  The
    same applies to a malformed response body.
    """
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not bearer:
        return None
    separator = "&" if "?" in url else "?"
    request = urllib.request.Request(
        f"{url}{separator}audience={audience}",
        headers={"Authorization": f"bearer {bearer}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            token = json.load(response)["value"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"could not mint an OIDC token, falling back to HMAC: {exc}", file=sys.stderr)
        return None
    return token if isinstance(token, str) and token else None


def sign(key: str, body: bytes, timestamp: str) -> str:
    message = f"{timestamp}.".encode("utf-8") + body
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def build_headers(body: bytes, oidc_token: str | None, hmac_key: str | None) -> dict:
    headers = {"Content-Type": "application/json", "User-Agent": "gomoku-arena"}
    # Not authentication: it only tells the edge (a Cloudflare rule) that this
    # is the league's own CI, so its bot and rate rules can be skipped for this
    # one path.  The endpoint still requires OIDC or HMAC on top of it.
    ci_token = os.environ.get("ARENA_CI_TOKEN")
    if ci_token:
        headers["X-Arena-CI"] = ci_token
    if oidc_token:
        headers["Authorization"] = f"Bearer {oidc_token}"
    if hmac_key:
        timestamp = str(int(time.time()))
        headers["X-Arena-Timestamp"] = timestamp
        headers["X-Arena-Signature"] = sign(hmac_key, body, timestamp)
    return headers


def post_once(endpoint: str, body: bytes, headers: dict) -> tuple[int, str]:
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        # Unreachable is exactly as retryable as a 502 from a cold proxy.
        return 0, str(exc.reason)
    except TimeoutError as exc:
        # The connection came up but the response did not: same retry class.
        return 0, f"timed out: {exc}"


def post(
    endpoint: str, body: bytes, headers: dict, delays: tuple[float, ...] = RETRY_DELAYS_S
) -> tuple[int, str]:
    """POST one payload, retrying what an edge or a restart can cause.

    The headers are built once by the caller, so every attempt carries the same
    body and the same signature: the HMAC timestamp only has to stay inside the
    server's 300-second window, which the delays above leave plenty of room for.
    """
    status, text = post_once(endpoint, body, headers)
    for attempt, delay in enumerate(delays, start=1):
        if status not in RETRY_STATUS:
            return status, text
        print(
            f"attempt {attempt}: {status or 'unreachable'}; retrying in {delay:.0f}s",
            file=sys.stderr,
        )
        time.sleep(delay)
        status, text = post_once(endpoint, body, headers)
    return status, text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arena.report", description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--endpoint", required=True, help="full URL of /api/results")
    parser.add_argument("--audience", default=DEFAULT_AUDIENCE)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    try:
        data = json.loads(args.result.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        # The artifact is produced by the unprivileged job, which may have died
        # before writing it.  A readable message beats a traceback in the log.
        print(f"could not read {args.result}: {exc}", file=sys.stderr)
        return 2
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
        if not isinstance(payload, dict):
            failures += 1
            print(f"skipping a payload that is not an object: {payload!r}"[:300])
            continue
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
        elif status == 0:
            failures += 1
            print(f"{key}: could not reach the server: {text[:300]}")
        elif status >= 400:
            failures += 1
            print(f"{key}: server responded {status}: {text[:300]}")
        else:
            print(f"{key}: recorded ({status})")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
