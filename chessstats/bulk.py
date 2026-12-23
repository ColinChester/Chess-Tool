"""One queue for all bulk Stockfish work: background warm runs and Deep jobs.

Every bulk job starts its own engine processes, so the number running at once
has to be limited across both kinds. Deep jobs were asked for by a person, so
they always go before waiting warm runs. Each waiting job keeps a player's
games in memory and makes everyone behind it wait, so only so many of either
kind may wait, and any more are refused.
"""
from __future__ import annotations

import logging
from collections import deque
from threading import Lock, Thread
from typing import Callable, Deque, Tuple

log = logging.getLogger("chessstats.bulk")

Job = Callable[[], None]


class DeepQueueFull(Exception):
    """As many Deep jobs are waiting as may."""


class VisitorQueueFull(DeepQueueFull):
    """This visitor has as many Deep jobs waiting as one visitor may."""


class BulkQueue:
    """Runs jobs on at most `slots` threads. A thread exists only while there
    is work: it takes waiting jobs until none are left, then ends."""

    def __init__(self, slots: int, max_waiting_warm: int, max_waiting_deep: int,
                 max_deep_per_visitor: int):
        self._slots = slots
        self._max_waiting_deep = max_waiting_deep
        self._max_deep_per_visitor = max_deep_per_visitor
        self._max_waiting_warm = max_waiting_warm
        self._lock = Lock()
        self._running = 0
        self._deep: Deque[Tuple[str, Job]] = deque()     # (visitor, job)
        self._warm: Deque[Job] = deque()

    def submit_deep(self, job: Job, visitor: str = "") -> None:
        """Run `job` now, or as soon as a slot is free. Raises DeepQueueFull,
        without keeping the job, if it would have to wait and too many are
        waiting already, in total or for this visitor. Raises RuntimeError if
        its thread can't be started."""
        with self._lock:
            if self._running >= self._slots:
                theirs = sum(1 for v, _ in self._deep if v == visitor)
                if theirs >= self._max_deep_per_visitor:
                    raise VisitorQueueFull
                if len(self._deep) >= self._max_waiting_deep:
                    raise DeepQueueFull
                self._deep.append((visitor, job))
                return
            self._start(job)

    def submit_warm(self, job: Job) -> bool:
        """Like submit_deep, but behind every Deep job. Returns False, without
        keeping the job, if too many warm runs are waiting already."""
        with self._lock:
            if self._running >= self._slots:
                if len(self._warm) >= self._max_waiting_warm:
                    return False
                self._warm.append(job)
                return True
            self._start(job)
        return True

    def deep_waiting(self) -> bool:
        """True if a Deep job is waiting, so a warm run should make way."""
        return bool(self._deep)

    def _start(self, job: Job) -> None:
        """Take a slot and start its thread. The caller holds the lock until
        the thread is known to run, so that no other job can queue behind a
        slot that is then given back. (`_work` needs the lock only after its
        first job, and start() doesn't wait for that.)"""
        self._running += 1
        try:
            Thread(target=self._work, args=(job,), daemon=True).start()
        except BaseException:
            self._running -= 1
            raise

    def _work(self, job: Job) -> None:
        while True:
            try:
                job()
            except BaseException:       # whatever happens, keep the slot usable
                log.exception("Bulk engine job failed")
            with self._lock:
                if self._deep:
                    job = self._deep.popleft()[1]
                elif self._warm:
                    job = self._warm.popleft()
                else:
                    self._running -= 1
                    return
