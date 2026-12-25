"""On a small host, a bulk run closes the review engine first if nobody is using it."""
import threading
import time

import pytest

from chessstats import engine
from chessstats.pgn import parse_game
from conftest import raw_game
from test_engine_limits import START, WAIT, FakeSearch


class FakeEngine(FakeSearch):
    """Records when it is opened and closed."""

    def __init__(self, name, log, on_search=lambda n: None):
        super().__init__(on_search)
        self.name, self.log = name, log
        log.append(f"open {name}")

    def close(self):
        self.log.append(f"close {self.name}")

    def quit(self):         # the analyzer closes it afterwards
        pass


@pytest.fixture
def host(monkeypatch, tmp_path):
    """An analyzer whose log lists the engines opened and closed, in order."""
    monkeypatch.setattr(engine, "CACHE_DIR", tmp_path / "engine")
    monkeypatch.setattr(engine, "_SHARED_ENGINE", None)
    monkeypatch.setattr(engine, "_SHARED_CLOSED", False)
    monkeypatch.setattr(engine, "_SHARED_USED", 0.0)
    monkeypatch.setattr(engine, "_CPUS", 1)
    monkeypatch.setattr(engine, "IDLE_CLOSE", 120)
    a = engine.EngineAnalyzer("fake")
    a.log, a.on_search = [], lambda n: None
    monkeypatch.setattr(a, "_open", lambda threads, hash_mb: (
        FakeEngine("bulk", a.log) if hash_mb == engine._BULK_HASH_MB
        else FakeEngine("review", a.log, lambda n: a.on_search(n))))
    a.grade = lambda: a.grade_move(START, "e2e4", depth=8)
    a.bulk = lambda: a.analyze([parse_game(raw_game(), "alice")])
    return a


def idle_for(monkeypatch, seconds):
    monkeypatch.setattr(engine, "_SHARED_USED", time.monotonic() - seconds)


def test_idle_review_engine_is_closed_before_the_bulk_one_opens(host, monkeypatch):
    host.grade()
    idle_for(monkeypatch, 121)
    assert host.bulk()
    assert host.log == ["open review", "close review", "open bulk", "close bulk"]
    assert host.grade()["cls"]                      # and it starts again when needed
    assert host.log[4:] == ["open review"]


@pytest.mark.parametrize("setting,idle", [(120, 60), (0, 10_000)])
def test_engine_stays_open_if_used_lately_or_by_default(host, monkeypatch, setting, idle):
    monkeypatch.setattr(engine, "IDLE_CLOSE", setting)
    host.grade()
    idle_for(monkeypatch, idle)
    host.bulk()
    assert host.log == ["open review", "open bulk", "close bulk"]


def test_use_restarts_the_idle_time(host, monkeypatch):
    host.grade()
    idle_for(monkeypatch, 121)
    host.grade()
    host.bulk()
    assert "close review" not in host.log


def test_nothing_is_closed_when_no_new_engine_is_needed(host, monkeypatch):
    host.bulk()
    host.grade()
    idle_for(monkeypatch, 121)
    host.bulk()                                     # every game is cached
    assert host.log == ["open bulk", "close bulk", "open review"]


@pytest.mark.parametrize("long_search", [False, True])
def test_engine_in_use_is_never_closed(host, monkeypatch, long_search):
    """Even if a search has lasted longer than the idle time."""
    host.grade()
    idle_for(monkeypatch, 121)
    searching, go_on = threading.Event(), threading.Event()

    def on_search(n):
        if not searching.is_set():
            if long_search:
                idle_for(monkeypatch, 121)
            searching.set()
            assert go_on.wait(WAIT)

    host.on_search, graded = on_search, {}
    grader = threading.Thread(target=lambda: graded.update(host.grade()), daemon=True)
    grader.start()
    assert searching.wait(WAIT)
    bulk = threading.Thread(target=host.bulk, daemon=True)
    bulk.start()
    if long_search:                                 # it waits for its turn first
        while not engine._SHARED_LOCK.waiting:
            assert bulk.is_alive()
    else:                                           # starting a search counted as use
        bulk.join(WAIT)
        assert not bulk.is_alive()
    assert "close review" not in host.log
    go_on.set()
    grader.join(WAIT)
    bulk.join(WAIT)
    assert graded["cls"]
    assert host.log == ["open review", "open bulk", "close bulk"]
