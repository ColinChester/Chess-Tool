"""A Stockfish that stops answering must be killed, and must not keep its slot,
the shared engine's lock or its process.

No Stockfish: a small UCI script (`FAKE_UCI`) hangs for real where that matters,
and an in-process fake covers the rest. Time limits are a fraction of a second.
"""
from __future__ import annotations

import os
import signal
import sys
import threading
import time

import chess
import chess.engine
import pytest
from conftest import raw_game
from fastapi.testclient import TestClient

import app as app_module
from chessstats import bulk, engine
from chessstats import profile as player_profile
from chessstats.cache import BoundedTTLCache
from chessstats.pgn import parse_game

WAIT = 10       # seconds before a stuck test fails; never reached when passing
SHORT = 0.3     # the search time limit while an engine is meant to hang
START = chess.STARTING_FEN

# Appends its pid to `pids`. The first `hangs` processes stop answering, without
# exiting, when they are sent the command in `hang_on`; later ones work.
FAKE_UCI = """#!{python}
import os, signal, sys
here = {here!r}
with open(here + "/pids", "a") as f:
    f.write(str(os.getpid()) + "\\n")
nth = len(open(here + "/pids").read().split())
hangs = nth <= int(open(here + "/hangs").read())
hang_on = open(here + "/hang_on").read()
for line in sys.stdin:
    cmd = line.split()[0] if line.split() else ""
    if hangs and cmd == hang_on:
        while True:
            signal.pause()
    if cmd == "uci":
        print("id name Fake\\nuciok", flush=True)
    elif cmd == "isready":
        print("readyok", flush=True)
    elif cmd == "go":
        print("info depth 8 score cp 20\\nbestmove (none)", flush=True)
    elif cmd == "quit":
        break
"""


class FakeUci:
    def __init__(self, folder):
        self.folder = folder
        self.path = folder / "engine"
        self.path.write_text(FAKE_UCI.format(python=sys.executable, here=str(folder)))
        self.path.chmod(0o755)
        (folder / "pids").write_text("")
        self.hang(0)

    def hang(self, processes, on="go"):
        (self.folder / "hangs").write_text(str(processes))
        (self.folder / "hang_on").write_text(on)

    @property
    def pids(self):
        return [int(p) for p in (self.folder / "pids").read_text().split()]

    def assert_gone(self, pids):
        """Dead and reaped: signal 0 still reaches a zombie."""
        deadline = time.monotonic() + WAIT
        for pid in pids:
            while True:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                assert time.monotonic() < deadline, f"engine {pid} was left behind"
                time.sleep(0.01)


@pytest.fixture
def uci(monkeypatch, tmp_path):
    folder = tmp_path / "uci"
    folder.mkdir()
    fake = FakeUci(folder)
    monkeypatch.setattr(engine, "CACHE_DIR", tmp_path / "engine")
    monkeypatch.setattr(engine, "_CPUS", 1)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", WAIT)
    monkeypatch.setattr(engine, "_SHARED_ENGINE", None)
    monkeypatch.setattr(engine, "_SHARED_CLOSED", False)
    monkeypatch.setattr(engine.EngineAnalyzer, "create", classmethod(
        lambda cls, depth=8, max_games=30: cls(str(fake.path), depth, max_games)))
    yield fake
    if engine._SHARED_ENGINE is not None:
        engine._SHARED_ENGINE.close()
    try:
        fake.assert_gone(fake.pids)     # no test may leave a process behind
    except AssertionError:
        for pid in fake.pids:           # or pytest couldn't exit either
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        raise


@pytest.fixture
def analyzer(uci):
    return engine.EngineAnalyzer.create()


@pytest.fixture
def api(monkeypatch):
    class FakeClient:
        def profile(self, username):
            return {"username": username}

        def stats(self, username):
            return {}

        def recent_games(self, username, limit=60, time_classes=None, until_uuid=None):
            return [raw_game(white=username, uuid=f"{username}-{i}") for i in range(5)]

    monkeypatch.setattr(app_module, "client", FakeClient())
    for name in ("_CACHE", "_GAMES", "_JOBS"):
        monkeypatch.setattr(app_module, name, BoundedTTLCache(20, ttl=600))
    monkeypatch.setattr(app_module, "_WARMING", {})
    monkeypatch.setattr(app_module, "_ACTIVE_JOBS", {})
    monkeypatch.setattr(app_module, "_BULK", bulk.BulkQueue(
        slots=1, max_waiting_warm=1, max_waiting_deep=2, max_deep_per_visitor=2))
    return TestClient(app_module.app, raise_server_exceptions=False)


def games(n):
    return [parse_game(raw_game(uuid=f"g-{i}"), "alice") for i in range(n)]


def within(fn, seconds=WAIT):
    """fn(), failing rather than blocking the suite if it never returns."""
    out = {}

    def run():
        try:
            out["value"] = fn()
        except BaseException as e:
            out["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), "still blocked"
    if "error" in out:
        raise out["error"]
    return out["value"]


# -- a process that really hangs -----------------------------------------------

def test_hung_grade_is_stopped_and_the_next_one_works(uci, analyzer, monkeypatch):
    uci.hang(1)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    result = within(lambda: analyzer.grade_move(START, "e2e4", depth=8))
    assert result["engine_failed"] and result["timed_out"]
    assert "too long" in result["error"]
    uci.assert_gone(uci.pids)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", WAIT)
    assert within(lambda: analyzer.grade_move(START, "e2e4", depth=8))["cls"]
    assert len(uci.pids) == 2


def test_waiting_request_gets_a_working_engine_after_a_hang(uci, analyzer, monkeypatch):
    uci.hang(1)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    out = {}
    real_stop = engine.EngineAnalyzer._stop

    def grade(name):
        out[name] = analyzer.grade_move(START, "e2e4", depth=8)

    second = threading.Thread(target=grade, args=("second",), daemon=True)

    def stop(self, process):
        # The first search has hung. Queue the second request before letting go.
        # (Called again, harmlessly, when the shared engine is discarded.)
        monkeypatch.setattr(engine.EngineAnalyzer, "_stop", real_stop)
        monkeypatch.setattr(engine, "SEARCH_TIMEOUT", WAIT)
        second.start()
        while not engine._SHARED_LOCK.waiting:
            assert second.is_alive()
        real_stop(self, process)

    monkeypatch.setattr(engine.EngineAnalyzer, "_stop", stop)
    within(lambda: grade("first"))
    second.join(WAIT)
    assert out["first"]["timed_out"]
    assert out["second"]["cls"]


@pytest.mark.parametrize("command", ["uci", "isready"])
def test_engine_that_hangs_while_starting_leaves_no_process(uci, analyzer, monkeypatch, command):
    uci.hang(1, on=command)
    monkeypatch.setattr(engine, "START_TIMEOUT", SHORT)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    assert within(lambda: analyzer.grade_move(START, "e2e4", depth=8))["timed_out"]
    uci.assert_gone(uci.pids)


def test_engine_that_ignores_quit_is_killed(uci, analyzer, monkeypatch):
    uci.hang(1, on="quit")
    start = analyzer._open

    def open_then_hurry(*args, **kwargs):
        # START_TIMEOUT covers both starting and quitting. Shorten it only once
        # the engine has started, which can take a while on a busy machine.
        started = start(*args, **kwargs)
        started.timeout = SHORT
        return started

    monkeypatch.setattr(analyzer, "_open", open_then_hurry)
    assert len(within(lambda: analyzer.analyze(games(1)))) == 1
    uci.assert_gone(uci.pids)


def test_one_hang_skips_one_game_only(uci, analyzer, monkeypatch):
    uci.hang(1)
    # Long enough for the script's healthy answers on a busy machine.
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", 1)
    todo = games(3)
    assert sorted(within(lambda: analyzer.analyze(todo))) == ["g-1", "g-2"]
    assert [analyzer._cache_path(g).exists() for g in todo] == [False, True, True]
    assert analyzer.gave_up is False
    uci.assert_gone(uci.pids)


@pytest.mark.parametrize("cpus", [1, 3])
def test_permanent_hang_gives_up_instead_of_timing_out_on_every_game(
        uci, analyzer, monkeypatch, cpus):
    uci.hang(1000)
    monkeypatch.setattr(engine, "_CPUS", cpus)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    assert within(lambda: analyzer.analyze(games(20))) == {}
    assert analyzer.gave_up is True
    # The other workers may each have started one more before the last timeout.
    workers = max(1, cpus - 1)
    assert len(uci.pids) <= engine.MAX_TIMEOUTS + workers - 1
    uci.assert_gone(uci.pids)


def test_deep_job_whose_only_game_hangs_says_so(uci, api, monkeypatch):
    """One timeout is too few to give up on, but it's still why there's no report."""
    monkeypatch.setattr(app_module, "WARM_THRESHOLD", 1)
    uci.hang(1)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    job = api.get("/api/report", params={"username": "a", "engine": True}
                  ).json()["meta"]["deep"]["job"]
    free = threading.Event()
    app_module._BULK.submit_warm(free.set)
    assert free.wait(WAIT)
    view = api.get("/api/deep-job", params={"job": job}).json()
    assert view["status"] == "error" and "stopped responding" in view["error"]


def test_hung_deep_job_reports_it_and_frees_the_slot(uci, api, monkeypatch):
    uci.hang(1000)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    params = {"username": "a", "engine": True}
    job = api.get("/api/report", params=params).json()["meta"]["deep"]["job"]
    free = threading.Event()
    app_module._BULK.submit_warm(free.set)
    assert free.wait(WAIT)
    view = api.get("/api/deep-job", params={"job": job}).json()
    assert view["status"] == "error"
    assert "stopped responding" in view["error"]
    assert len(app_module._CACHE) == 0
    # Once the engine works again, so does asking again.
    uci.hang(0)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", WAIT)
    api.get("/api/report", params=params)
    free.clear()
    app_module._BULK.submit_warm(free.set)
    assert free.wait(WAIT)
    assert api.get("/api/report", params=params).json()["meta"]["engine_games"] == 5


# -- what a visitor sees ----------------------------------------------------------

def test_hung_review_is_a_clear_error(uci, api, monkeypatch):
    uci.hang(1)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    r = within(lambda: api.get("/api/review", params={"username": "a", "uuid": "a-0"}))
    assert r.status_code == 503
    assert "too long" in r.json()["detail"] and "try again" in r.json()["detail"]
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", WAIT)
    r = within(lambda: api.get("/api/review", params={"username": "a", "uuid": "a-0"}))
    assert r.status_code == 200 and len(r.json()["moves"]) == 7


def test_crashed_review_is_a_clear_error(uci, api, monkeypatch):
    def crash(self, *a, **k):
        raise chess.engine.EngineTerminatedError("died")

    monkeypatch.setattr(engine.EngineAnalyzer, "review_game", crash)
    r = api.get("/api/review", params={"username": "a", "uuid": "a-0"})
    assert r.status_code == 503
    assert "try again" in r.json()["detail"]


@pytest.mark.parametrize("path", ["/api/practice/grade", "/api/board/move"])
def test_hung_move_grading_is_a_clear_error(uci, api, monkeypatch, path):
    uci.hang(1)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    r = within(lambda: api.get(path, params={"fen": START, "move": "e2e4"}))
    assert r.status_code == 503
    assert "too long" in r.json()["detail"] and "try again" in r.json()["detail"]


def test_hung_trainer_answer_does_not_count_as_a_miss(uci, api, monkeypatch):
    player_profile.add_cards("a", [{
        "fen": START, "played_uci": "a2a3", "played_san": "a3", "best_uci": "e2e4",
        "best_san": "e4", "loss": 150, "cause": None, "what": None, "ask": None, "ply": 1}])
    card = player_profile.due_cards("a")[0]
    body = {"username": "a", "card_id": card["card_id"], "uci": "d2d4"}
    uci.hang(1000)
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", SHORT)
    r = within(lambda: api.post("/api/trainer/answer", json=body))
    assert r.status_code == 503 and "too long" in r.json()["detail"]
    assert player_profile.get_card("a", card["card_id"]) == card
    # The stored engine move is right whether or not Stockfish answers.
    r = within(lambda: api.post("/api/trainer/answer", json={**body, "uci": "e2e4"}))
    assert r.status_code == 200 and r.json()["correct"] is True


# -- the edges of the time limit -----------------------------------------------------

class SlowSearch:
    """An in-process engine whose search ends when it is closed."""

    def __init__(self, on_close):
        self.closed = threading.Event()
        self.on_close = on_close

    def analyse(self, board, limit):
        assert limit.time is None       # a timed search would return a shallow result
        assert self.closed.wait(WAIT)
        return self.on_close()

    def close(self):
        self.closed.set()


def test_answer_that_arrives_as_the_engine_is_stopped_is_not_used(analyzer, monkeypatch):
    """The engine is already closed by then, so it mustn't look usable."""
    monkeypatch.setattr(engine, "SEARCH_TIMEOUT", 0.01)
    with pytest.raises(engine.EngineTimeout):
        analyzer._search(SlowSearch(lambda: {"score": None}), chess.Board(), 8)


def test_search_that_ends_in_time_leaves_the_engine_open(analyzer, monkeypatch):
    timers = []

    class Timer(threading.Timer):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            timers.append(self)

    monkeypatch.setattr(threading, "Timer", Timer)

    class Quick:
        closed = False

        def analyse(self, board, limit):
            return {"depth": limit.depth}

        def close(self):
            self.closed = True

    quick = Quick()
    assert analyzer._search(quick, chess.Board(), 8) == {"depth": 8}
    timers[0].join(WAIT)
    timers[0].function()        # as if it had fired just too late
    assert quick.closed is False


def test_other_engine_errors_are_not_called_timeouts(analyzer):
    class Dead:
        def analyse(self, board, limit):
            raise chess.engine.EngineTerminatedError("died")

    with pytest.raises(chess.engine.EngineTerminatedError):
        analyzer._search(Dead(), chess.Board(), 8)
