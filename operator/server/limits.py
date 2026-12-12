"""A small in-process rate limiter.

Cloudflare already applies bot and rate rules in front of the league, but a
request that reaches the origin some other way -- a tunnel bypass, a test, a
future deployment without the edge -- should still not be able to spend the
server's CPU without bound.  This is a backstop, not a billing meter: no extra
dependency, one dict, one lock.

Counts live in the process, so a second uvicorn worker would double every budget.
The service runs a single worker (it writes to one SQLite file), which is why a
process-local limiter is honest here.
"""

from __future__ import annotations

import threading
import time
from collections import deque

# Per client and per window.  Reads are cheap and are what the pages need; writes
# touch SQLite and dispatch workflows.
WRITE_LIMIT = 30
READ_LIMIT = 300
WINDOW_S = 60.0

# An upper bound on tracked clients, so a spray from many addresses cannot grow
# the table without limit.  Hitting it simply forgets everyone.
MAX_CLIENTS = 4096


class RateLimiter:
    def __init__(
        self,
        write_limit: int = WRITE_LIMIT,
        read_limit: int = READ_LIMIT,
        window_s: float = WINDOW_S,
    ) -> None:
        self.write_limit = write_limit
        self.read_limit = read_limit
        self.window_s = window_s
        self._hits: dict[tuple[str, bool], deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, client: str, write: bool) -> bool:
        """Record one request; return False when the budget is exhausted."""
        now = time.monotonic()
        cutoff = now - self.window_s
        limit = self.write_limit if write else self.read_limit
        key = (client, write)

        with self._lock:
            if len(self._hits) > MAX_CLIENTS:
                self._hits.clear()
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True
