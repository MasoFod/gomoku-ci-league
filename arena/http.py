"""JSON GET for the league API, with a user agent the edge will accept.

Cloudflare's Browser Integrity Check answers the default ``Python-urllib/x.y``
signature with ``error code: 1010`` -- a 403 on *every* path of the league,
including ``/healthz``.  That one fact explains both symptoms the workflows used
to show: the opponent draw silently fell back to a uniform pick, and the
tournaments died outright because their roster came from the same call.  It is
also why ``arena.report`` was never affected: it already sent a real name.

So the header is set here, once, and both callers go through it.  These requests
are the *fallback* now: the rating table normally comes from ``arena.snapshot``,
which is a file the workflow fetched from the server's data branch and which no
edge can refuse.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = "gomoku-arena"
TIMEOUT_S = 20

# 403 belongs here even though it can also mean "the league refused you": the
# edge answers 403 for a blocked signature, and one wasted retry is cheaper than
# a tournament that never starts.  The API itself answers 401 for a bad caller.
RETRY_STATUS = frozenset({403, 408, 429, 500, 502, 503, 504})
RETRY_DELAYS_S = (2.0, 5.0)


def get_json(
    url: str, timeout_s: float = TIMEOUT_S, delays: tuple[float, ...] = RETRY_DELAYS_S
) -> dict:
    """GET one JSON document, retrying what an edge or a restart can cause.

    Failures are re-raised as they come from ``urlopen`` (``HTTPError`` and
    ``URLError`` are both ``OSError``; bad JSON is ``ValueError``), so callers
    keep the handling they already have: ``arena.daily`` degrades to "no
    ratings", ``arena.league`` fails loudly with the status in the message.

    A truncated body is retried too.  A CDN that answers 200 with half a document
    (or with an HTML error page) raises ``ValueError`` from ``json.load``, which
    is exactly the transient edge fault the status list is about; and a timeout
    while *reading* the body is a bare ``TimeoutError``, not a ``URLError``.
    """
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    last: Exception | None = None
    for delay in (0.0, *delays):
        if last is not None:
            print(f"{url}: {last}; retrying in {delay:.0f}s", file=sys.stderr)
            time.sleep(delay)
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUS:
                raise
            last = exc
        except urllib.error.URLError as exc:
            last = exc
        except (TimeoutError, ValueError) as exc:
            last = exc
    if last is None:  # pragma: no cover - the loop always runs at least once
        raise RuntimeError(f"{url}: no attempt was made")
    raise last
