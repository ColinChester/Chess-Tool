"""Small thread-safe in-memory cache with a size cap and a TTL.

Used for the per-user report and raw-games caches so a public deployment can't
grow memory without bound as more usernames are looked up.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Generic, Hashable, Optional, TypeVar

V = TypeVar("V")


class BoundedTTLCache(Generic[V]):
    """LRU cache: holds at most `max_entries` items, each for `ttl` seconds.

    Reading an entry marks it as recently used. When the cache is full, the
    least recently used entry is evicted. Expired entries are dropped on read
    and swept on write.

    With `weigh`, the entries' weights may also add up to at most `max_weight`,
    except that the newest entry always stays.
    """

    def __init__(self, max_entries: int, ttl: float, max_weight: float = float("inf"),
                 weigh: Callable[[V], float] = lambda value: 0):
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.max_entries = max_entries
        self.ttl = ttl
        self.max_weight = max_weight
        self._weigh = weigh
        self._data: "OrderedDict[Hashable, tuple[float, V]]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Hashable) -> Optional[V]:
        now = time.time()
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            ts, value = hit
            if now - ts >= self.ttl:
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: Hashable, value: V) -> None:
        now = time.time()
        with self._lock:
            self._data[key] = (now, value)
            self._data.move_to_end(key)
            self._sweep(now)
            weight = sum(self._weigh(v) for _, v in self._data.values())
            while len(self._data) > 1 and (len(self._data) > self.max_entries
                                           or weight > self.max_weight):
                _, (_, oldest) = self._data.popitem(last=False)
                weight -= self._weigh(oldest)

    def pop(self, key: Hashable, default: Any = None) -> Any:
        with self._lock:
            hit = self._data.pop(key, None)
            return default if hit is None else hit[1]

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def _sweep(self, now: float) -> None:
        # Entries are in LRU order, not insertion-time order, so scan all.
        # The cap keeps this cheap.
        expired = [k for k, (ts, _) in self._data.items() if now - ts >= self.ttl]
        for k in expired:
            del self._data[k]
