"""Per-client rate limits, so a public deployment can't be kept busy by one
visitor. In-process and dependency-free, which fits the app's single-process
deployment (its caches and background jobs are in-process too).

Each API route belongs to a group with its own budget of requests per client
per rolling minute:

- ``report``: /api/report fetches from chess.com and starts background
  Stockfish work, so it gets the smallest budget.
- ``engine``: routes that run Stockfish on each call.
- ``api``: everything else under /api/, including the page's polling.

The page and static files are never limited. A budget of 0 turns a group's
limit off.
"""
from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict, deque
from typing import Callable, Dict, Optional, Tuple

WINDOW = 60.0  # seconds

DEFAULT_LIMITS: Dict[str, int] = {"report": 10, "engine": 30, "api": 240}

ENV_VARS = {"report": "RATE_LIMIT_REPORT", "engine": "RATE_LIMIT_ENGINE",
            "api": "RATE_LIMIT_API"}

ENGINE_PATHS = frozenset({
    "/api/review", "/api/practice/grade", "/api/board/move", "/api/trainer/answer",
    "/api/progress/answer",
})


def group_for(path: str) -> Optional[str]:
    """The rate-limit group for a request path, or None if it isn't limited."""
    if path == "/api/report":
        return "report"
    if path in ENGINE_PATHS:
        return "engine"
    if path.startswith("/api/"):
        return "api"
    return None


def limits_from_env() -> Dict[str, int]:
    limits = dict(DEFAULT_LIMITS)
    for group, var in ENV_VARS.items():
        raw = os.environ.get(var)
        if raw is None:
            continue
        try:
            limits[group] = max(0, int(raw))
        except ValueError:
            pass  # keep the default rather than fail to start
    return limits


def trusted_proxies_from_env() -> int:
    try:
        return max(0, int(os.environ.get("RATE_LIMIT_TRUSTED_PROXIES", "0")))
    except ValueError:
        return 0


def client_ip(peer: Optional[str], forwarded_for: Optional[str],
              trusted_proxies: int) -> str:
    """The address to count requests against.

    With no trusted proxies the TCP peer is used and X-Forwarded-For is
    ignored, since any client can write that header. Behind N proxies that
    each append the address they saw, the client is the Nth entry from the
    right; entries further left could have been written by the client."""
    peer = peer or "unknown"
    if trusted_proxies <= 0 or not forwarded_for:
        return peer
    hops = [h.strip() for h in forwarded_for.split(",") if h.strip()]
    if not hops:
        return peer
    return hops[-trusted_proxies] if len(hops) >= trusted_proxies else hops[0]


class RateLimiter:
    """Sliding-window limiter: at most ``limits[group]`` requests per client in
    any ``WINDOW`` seconds. Thread-safe. Tracks at most ``max_clients``
    (client, group) pairs, dropping the least recently seen first, so memory
    stays bounded however many addresses show up."""

    def __init__(self, limits: Dict[str, int], max_clients: int = 10_000,
                 clock: Callable[[], float] = time.monotonic):
        self.limits = dict(limits)
        self.max_clients = max_clients
        self._clock = clock
        self._hits: "OrderedDict[Tuple[str, str], deque]" = OrderedDict()
        self._lock = threading.Lock()

    def check(self, client: str, group: str) -> Tuple[bool, int]:
        """Record a request. Returns (allowed, seconds to wait if refused)."""
        limit = self.limits.get(group, 0)
        if limit <= 0:
            return True, 0
        now = self._clock()
        key = (client, group)
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = self._hits[key] = deque()
            self._hits.move_to_end(key)
            while hits and now - hits[0] >= WINDOW:
                hits.popleft()
            if len(hits) >= limit:
                retry = max(1, int(WINDOW - (now - hits[0])) + 1)
                return False, min(retry, int(WINDOW))
            hits.append(now)
            while len(self._hits) > self.max_clients:
                self._hits.popitem(last=False)
            return True, 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._hits)
