"""Limits on Stockfish work: one shared slot pool for warm runs and Deep jobs,
capped search depths, and reviews that let short requests in.

No Stockfish: a fake analyzer keeps the real `EngineAnalyzer.analyze` and
replaces only the engine process. Threads are ordered with events, not sleeps.
"""
from __future__ import annotations

import queue
import threading
import time

import chess
import chess.engine
import pytest
from conftest import raw_game
from fastapi.testclient import TestClient

import app as app_module
from chessstats import bulk, engine
from chessstats.cache import BoundedTTLCache
from chessstats.pgn import parse_game

WAIT = 10       # seconds before a stuck test fails; never reached when passing
START = chess.STARTING_FEN


class FakeClient:
    """Two games per user, with uuids that name the user."""

    def profile(self, username):
        return {"username": username}

    def stats(self, username):
        return {}

    def recent_games(self, username, limit=60, time_classes=None, until_uuid=None):
        return [raw_game(white=username, uuid=f"{username}-{i}") for i in range(2)]


class FakeStockfish:
    """Stands in for bulk engine processes. Each game waits for its user's
    gate, so a test decides exactly when work finishes."""

    def __init__(self):
        self.started: queue.Queue = queue.Queue()
        self.order: list[str] = []
        self.gates: dict[str, threading.Event] = {}
        self.broken: set[str] = set()       # users whose whole run raises `error`
        self.error: BaseException = RuntimeError("engine exploded")
        self.active = self.peak = 0
        self.lock = threading.Lock()

    def gate(self, user):
        with self.lock:
            return self.gates.setdefault(user, threading.Event())

    def next_started(self):
        return self.started.get(timeout=WAIT)

    def analyzer(self, depth=12, max_games=30):
        fake = self

        class Analyzer(engine.EngineAnalyzer):
            def _open(self, threads, hash_mb):
                return FakeProcess()

            def analyze(self, games, *args, **kwargs):
                user = games[0].uuid.rsplit("-", 1)[0]
                with fake.lock:
                    fake.active += 1
                    fake.peak = max(fake.peak, fake.active)
                try:
                    if user in fake.broken:
                        fake.started.put(user)
                        assert fake.gate(user).wait(WAIT)
                        raise fake.error
                    return super().analyze(games, *args, **kwargs)
                finally:
                    with fake.lock:
                        fake.active -= 1

            def _eval_game(self, process, g):
                fake.order.append(g.uuid)
                fake.started.put(g.uuid)
                assert fake.gate(g.uuid.rsplit("-", 1)[0]).wait(WAIT)
                return engine.GameEval(uuid=g.uuid, result=g.user_result,
                                       time_class=g.time_class,
                                       opening_name=g.opening_name, user_color="white")

        return Analyzer("fake", depth=depth, max_games=max_games)


class FakeProcess:
    def quit(self):
        pass

    close = quit


def queue_of(slots=1, warm=1, deep=2, per_visitor=3):
    return bulk.BulkQueue(slots=slots, max_waiting_warm=warm, max_waiting_deep=deep,
                          max_deep_per_visitor=per_visitor)


@pytest.fixture
def sf(monkeypatch, tmp_path):
    fake = FakeStockfish()
    monkeypatch.setattr(engine, "CACHE_DIR", tmp_path / "engine")
    monkeypatch.setattr(engine, "_CPUS", 1)
    monkeypatch.setattr(engine.EngineAnalyzer, "create",
                        classmethod(lambda cls, **kw: fake.analyzer(**kw)))
    monkeypatch.setattr(app_module, "client", FakeClient())
    for name in ("_CACHE", "_GAMES", "_JOBS"):
        monkeypatch.setattr(app_module, name, BoundedTTLCache(20, ttl=600))
    monkeypatch.setattr(app_module, "_WARMING", {})
    monkeypatch.setattr(app_module, "_ACTIVE_JOBS", {})
    monkeypatch.setattr(app_module, "_BULK", queue_of())
    yield fake
    for user in "abcde":
        fake.gate(user).set()
    drain()


@pytest.fixture
def api():
    return TestClient(app_module.app)


def drain():
    """Wait until everything submitted so far has finished. The marker is a
    warm job because those run last, and a Deep one would interrupt warm runs.
    It is refused while the queue is full, so keep offering it."""
    done = threading.Event()
    deadline = time.monotonic() + WAIT
    while not app_module._BULK.submit_warm(done.set):
        assert time.monotonic() < deadline
    assert done.wait(WAIT)


def report(api, user, deep=False, visitor=None):
    r = api.get("/api/report", params={"username": user, "engine": deep},
                headers={"X-Forwarded-For": visitor} if visitor else {})
    assert r.status_code == 200, r.text
    return r.json()


def status(api, user):
    return api.get("/api/engine-status", params={"username": user}).json()


# -- one shared limit -------------------------------------------------------

def test_warm_runs_for_different_users_take_turns(api, sf):
    report(api, "a")
    assert sf.next_started() == "a-0"
    report(api, "b")
    assert status(api, "b")["state"] == "queued"
    sf.gate("a").set()
    sf.gate("b").set()
    assert [sf.next_started() for _ in range(3)] == ["a-1", "b-0", "b-1"]
    drain()
    assert sf.peak == 1


def test_warm_run_is_skipped_when_the_queue_is_full(api, sf):
    report(api, "a")
    sf.next_started()
    report(api, "b")
    report(api, "c")
    assert status(api, "c")["state"] == "idle"
    sf.gate("a").set()
    sf.gate("b").set()
    sf.gate("c").set()
    drain()
    assert sf.order == ["a-0", "a-1", "b-0", "b-1"]


def test_skipped_user_can_be_warmed_later(api, sf):
    for user in "abc":
        report(api, user)
    for user in "abc":
        sf.gate(user).set()
    drain()
    app_module._warm_async("c", app_module._GAMES.get("c")[1])
    drain()
    assert sf.order[-2:] == ["c-0", "c-1"]


def test_deep_job_interrupts_a_warm_run_and_goes_before_waiting_ones(api, sf):
    report(api, "a")
    assert sf.next_started() == "a-0"
    report(api, "b")
    job = report(api, "c", deep=True)["meta"]["deep"]
    assert job["status"] == "queued"
    for user in "abc":
        sf.gate(user).set()
    drain()
    # a's run stops after the game in progress; c is next, ahead of b.
    assert sf.order == ["a-0", "c-0", "c-1", "b-0", "b-1"]
    assert sf.peak == 1
    done = api.get("/api/deep-job", params={"job": job["job"]}).json()
    assert done["status"] == "done"
    assert done["result"]["meta"]["engine_games"] == 2


def test_deep_job_is_not_cut_short_by_another_deep_job(api, sf):
    report(api, "a", deep=True)
    sf.next_started()
    report(api, "b", deep=True)
    sf.gate("a").set()
    sf.gate("b").set()
    drain()
    assert sf.order == ["a-0", "a-1", "b-0", "b-1"]


# -- how many Deep jobs may wait --------------------------------------------------

def deep_view(api, job_id):
    return api.get("/api/deep-job", params={"job": job_id}).json()


def fill_queue(api, sf):
    """a is running; b and c wait, which is as many as may."""
    jobs = {u: report(api, u, deep=True)["meta"]["deep"] for u in "abc"}
    assert sf.next_started() == "a-0"
    return jobs


def test_full_queue_still_gives_the_quick_report(api, sf):
    fill_queue(api, sf)
    data = report(api, "d", deep=True)
    assert data["engine_used"] is False
    assert data["overall"]["games"] == 2
    deep = data["meta"]["deep"]
    # What app.js needs: "queued" shows "queued behind other requests" at first,
    # and its first poll of this id must then explain and stop the polling.
    assert deep["status"] == "queued" and deep["busy"] is True
    view = deep_view(api, deep["job"])
    assert view["status"] == "error"
    assert "busy" in view["error"] and "try again" in view["error"]
    assert deep["error"] == view["error"]
    for user in "abcd":
        sf.gate(user).set()
    drain()
    assert not any(name.startswith("d-") for name in sf.order)


def test_joining_a_running_or_waiting_job_works_when_the_queue_is_full(api, sf):
    jobs = fill_queue(api, sf)
    for user in "abc":
        again = report(api, user, deep=True)["meta"]["deep"]
        assert again["job"] == jobs[user]["job"]
        assert "busy" not in again


def test_refused_job_leaves_nothing_behind_and_can_be_retried(api, sf):
    fill_queue(api, sf)
    report(api, "d", deep=True)
    assert len(app_module._JOBS) == 0
    assert len(app_module._ACTIVE_JOBS) == 3
    assert len(app_module._CACHE) == 0
    for user in "abcd":
        sf.gate(user).set()
    drain()
    deep = report(api, "d", deep=True)["meta"].get("deep")
    assert deep is None or "busy" not in deep
    drain()
    assert sf.order[-2:] == ["d-0", "d-1"]


def test_one_visitor_cannot_fill_the_queue(api, sf, monkeypatch):
    monkeypatch.setattr(app_module, "TRUSTED_PROXIES", 1)
    monkeypatch.setattr(app_module, "_BULK", queue_of(deep=2, per_visitor=1))
    for user in "ab":                                   # one running, one waiting
        assert "busy" not in report(api, user, deep=True, visitor="1.1.1.1")["meta"]["deep"]
    # A forged entry to the left of the proxy's doesn't make a new visitor.
    refused = report(api, "c", deep=True, visitor="9.9.9.9, 1.1.1.1")["meta"]["deep"]
    assert refused["busy"] is True
    assert "already" in deep_view(api, refused["job"])["error"]
    assert "busy" not in report(api, "d", deep=True, visitor="2.2.2.2")["meta"]["deep"]
    # Joining someone else's job doesn't count against anyone.
    assert "busy" not in report(api, "d", deep=True, visitor="1.1.1.1")["meta"]["deep"]


def test_visitor_may_queue_again_once_their_job_starts():
    q = queue_of(deep=5, per_visitor=1)
    gates = [threading.Event() for _ in range(3)]
    started = queue.Queue()

    def job(n):
        def run():
            started.put(n)
            assert gates[n].wait(WAIT)
        return run

    q.submit_deep(job(0), "v")
    assert started.get(timeout=WAIT) == 0
    q.submit_deep(job(1), "v")
    with pytest.raises(bulk.VisitorQueueFull):
        q.submit_deep(job(2), "v")
    gates[0].set()
    assert started.get(timeout=WAIT) == 1
    q.submit_deep(job(2), "v")
    gates[1].set()
    gates[2].set()
    assert started.get(timeout=WAIT) == 2


def test_waiting_job_is_not_forgotten_however_long_it_takes(api, sf, monkeypatch):
    """Jobs used to expire 30 minutes after they were requested, and could be
    evicted by newer ones, even while waiting or running."""
    monkeypatch.setattr(app_module, "_JOBS", BoundedTTLCache(1, ttl=1800))
    jobs = fill_queue(api, sf)
    now = time.time()
    with monkeypatch.context() as m:
        m.setattr("chessstats.cache.time.time", lambda: now + 7200)
        assert deep_view(api, jobs["a"]["job"])["status"] == "running"
        assert deep_view(api, jobs["c"]["job"])["status"] == "queued"
        for user in "abc":
            sf.gate(user).set()
        drain()
        # The 30 minutes to collect a result start when it is finished.
        assert deep_view(api, jobs["c"]["job"])["status"] == "done"
    assert app_module._ACTIVE_JOBS == {}


def test_deep_job_without_any_analysed_game_is_an_error_and_not_cached(api, sf, monkeypatch):
    def crash(self, process, g):
        raise chess.engine.EngineTerminatedError("died")

    real = sf.analyzer

    def broken(**kw):
        a = real(**kw)
        a._eval_game = crash.__get__(a)
        return a

    monkeypatch.setattr(sf, "analyzer", broken)
    job = report(api, "a", deep=True)["meta"]["deep"]["job"]
    drain()
    assert deep_view(api, job)["status"] == "error"
    assert len(app_module._CACHE) == 0


def test_deep_report_cut_short_by_a_hanging_engine_is_shown_but_not_cached(
        api, sf, monkeypatch):
    class ThreeGames(FakeClient):
        def recent_games(self, username, limit=60, time_classes=None, until_uuid=None):
            return [raw_game(white=username, uuid=f"{username}-{i}") for i in range(3)]

    monkeypatch.setattr(app_module, "client", ThreeGames())
    real = sf.analyzer

    def hangs_after_one_game(**kw):
        a = real(**kw)
        evaluate = a._eval_game

        def eval_game(process, g):
            if g.uuid != "a-0":
                raise engine.EngineTimeout("hung")
            return evaluate(process, g)

        a._eval_game = eval_game
        return a

    monkeypatch.setattr(sf, "analyzer", hangs_after_one_game)
    sf.gate("a").set()
    first = report(api, "a", deep=True)
    drain()
    view = deep_view(api, first["meta"]["deep"]["job"])
    assert view["status"] == "done"
    assert view["result"]["meta"]["engine_games"] == 1
    monkeypatch.setattr(sf, "analyzer", real)
    report(api, "a", deep=True)                 # not answered from the cache
    drain()
    assert sf.order == ["a-0", "a-1", "a-2"]


# -- slots come back after errors ---------------------------------------------

def test_failed_warm_run_frees_its_slot(api, sf):
    sf.broken.add("a")
    report(api, "a")
    assert sf.next_started() == "a"
    report(api, "b")
    sf.gate("a").set()
    assert sf.next_started() == "b-0"
    assert status(api, "a")["state"] == "idle"


@pytest.mark.parametrize("error", [RuntimeError("engine exploded"),
                                   SystemExit("engine exploded")])
def test_failed_deep_job_reports_the_error_and_frees_its_slot(api, sf, error):
    sf.broken.add("a")
    sf.error = error
    job = report(api, "a", deep=True)["meta"]["deep"]["job"]
    assert sf.next_started() == "a"
    report(api, "b")
    sf.gate("a").set()
    assert sf.next_started() == "b-0"
    view = api.get("/api/deep-job", params={"job": job}).json()
    assert view["status"] == "error"
    assert "engine exploded" in view["error"]


def test_queue_survives_a_job_that_raises():
    q = queue_of()
    hold, done = threading.Event(), threading.Event()

    def bad():
        assert hold.wait(WAIT)
        raise SystemExit        # not an Exception: must not kill the slot

    q.submit_deep(bad)
    q.submit_deep(done.set)
    hold.set()
    assert done.wait(WAIT)


@pytest.fixture
def no_threads(monkeypatch):
    class NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(bulk, "Thread", NoThread)
        yield m


def test_slot_is_returned_if_its_thread_cannot_start(no_threads):
    q = queue_of(warm=0)
    with pytest.raises(RuntimeError):
        q.submit_deep(lambda: None)
    no_threads.undo()
    done = threading.Event()
    assert q.submit_warm(done.set)
    assert done.wait(WAIT)


def test_job_submitted_while_another_thread_fails_to_start_still_runs(monkeypatch):
    """The second job must not queue behind a slot that is about to vanish."""
    q = queue_of(warm=0)
    done = threading.Event()
    second = threading.Thread(target=lambda: q.submit_deep(done.set), daemon=True)

    class FailsOnce(threading.Thread):
        def start(self):
            monkeypatch.setattr(bulk, "Thread", threading.Thread)
            second.start()
            second.join(0.2)    # time to queue, unless it is made to wait
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(bulk, "Thread", FailsOnce)
    with pytest.raises(RuntimeError):
        q.submit_deep(lambda: None)
    assert done.wait(2)


def test_deep_job_that_finishes_during_the_request_is_returned(api, sf, monkeypatch):
    """The page doesn't poll a job reported as done, so its result has to be
    in the response."""
    real = app_module._build_report

    def slow_quick_report(ctx, evals, now):
        if not evals:                   # the quick report, on the request thread
            sf.gate("a").set()
            drain()
        return real(ctx, evals, now)

    monkeypatch.setattr(app_module, "_build_report", slow_quick_report)
    assert report(api, "a", deep=True)["meta"]["engine_games"] == 2


def test_report_still_answers_if_no_thread_can_start(sf, no_threads):
    games = [parse_game(g, "a") for g in FakeClient().recent_games("a")]
    app_module._warm_async("a", games)
    assert app_module._WARMING == {}
    ctx = {"parsed": games}
    job = app_module._start_deep_job("key", sf.analyzer(), ctx)
    assert job["status"] == "error"     # not "queued", which the page polls forever
    no_threads.undo()


# -- what the page is told ------------------------------------------------------

# app.js shows "Analyzing games in the background" when `available` is true and
# cached < total, so `available` must be false unless a run is really going.

def test_status_while_running_then_ready(api, sf):
    report(api, "a")
    sf.next_started()
    assert status(api, "a") == {"available": True, "state": "running", "warming": True,
                                "total": 2, "cached": 0}
    sf.gate("a").set()
    drain()
    assert status(api, "a") == {"available": True, "state": "ready", "warming": False,
                                "total": 2, "cached": 2}


def test_status_claims_no_work_while_queued_or_skipped(api, sf):
    report(api, "a")
    sf.next_started()
    report(api, "b")
    report(api, "c")
    assert status(api, "b") == {"available": False, "state": "queued", "warming": False,
                                "total": 2, "cached": 0}
    assert status(api, "c") == {"available": False, "state": "idle", "warming": False,
                                "total": 2, "cached": 0}


def test_status_for_an_unknown_user_is_idle(api, sf):
    assert status(api, "d") == {"available": False, "state": "idle", "warming": False,
                                "total": 0, "cached": 0}


def test_status_without_an_engine(api):
    s = status(api, "d")
    assert s["available"] is False and s["state"] == "unavailable"


# -- depth cap --------------------------------------------------------------------

@pytest.fixture
def depths(monkeypatch):
    """Depths that reach the analyzer, with the server settings used on Render."""
    seen = []

    class Analyzer:
        def grade_move(self, fen, uci, depth, beginner=False):
            seen.append(depth)
            return {"cls": "Best", "comment": "", "coach": None}

        def review_game(self, g, depth, focus_cause=None):
            seen.append(depth)
            return {"depth": depth}

    monkeypatch.setattr(engine.EngineAnalyzer, "create",
                        classmethod(lambda cls, **kw: Analyzer()))
    monkeypatch.setattr(app_module, "client", FakeClient())
    monkeypatch.setattr(app_module, "_GAMES", BoundedTTLCache(5, ttl=600))
    monkeypatch.setattr(app_module, "REVIEW_DEPTH", 10)
    monkeypatch.setattr(app_module, "MAX_DEPTH", 11)
    return seen


REQUESTS = [
    ("/api/review", {"username": "a", "uuid": "a-0"}),
    ("/api/practice/grade", {"fen": START, "move": "e2e4"}),
    ("/api/board/move", {"fen": START, "move": "e2e4"}),
]


@pytest.mark.parametrize("path,params", REQUESTS)
@pytest.mark.parametrize("asked,used", [(20, 11), (11, 11), (9, 9), (None, 10)])
def test_depth_is_clamped_to_the_server_maximum(api, depths, path, params, asked, used):
    if asked is not None:
        params = {**params, "depth": asked}
    r = api.get(path, params=params)
    assert r.status_code == 200, r.text
    assert depths == [used]
    assert r.json()["depth"] == used        # the caller can see the clamp


def test_board_default_stays_at_12_when_reviews_go_deeper(api, depths, monkeypatch):
    monkeypatch.setattr(app_module, "REVIEW_DEPTH", 14)
    monkeypatch.setattr(app_module, "MAX_DEPTH", 20)
    api.get("/api/board/move", params={"fen": START, "move": "e2e4"})
    assert depths == [12]


def test_review_depth_setting_cannot_exceed_the_maximum(api, depths, monkeypatch):
    monkeypatch.setattr(app_module, "REVIEW_DEPTH", 14)
    api.get("/api/practice/grade", params={"fen": START, "move": "e2e4"})
    assert depths == [11]


# -- reviews share the engine ---------------------------------------------------------

class FakeSearch:
    """A shared engine whose searches call `on_search(n)` (n counts from 1)."""

    def __init__(self, on_search=lambda n: None):
        self.callers = []
        self.on_search = on_search

    def analyse(self, board, limit):
        self.callers.append(threading.current_thread().name)
        self.on_search(len(self.callers))
        return {"score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE),
                "pv": [next(iter(board.legal_moves))]}

    def close(self):
        pass


@pytest.fixture
def analyzer(monkeypatch, tmp_path):
    monkeypatch.setattr(engine, "CACHE_DIR", tmp_path / "engine")
    monkeypatch.setattr(engine, "_SHARED_ENGINE", None)
    monkeypatch.setattr(engine, "_SHARED_CLOSED", False)
    return engine.EngineAnalyzer("fake")


def test_grading_a_move_does_not_wait_for_a_whole_review(analyzer, monkeypatch):
    graded = {}
    grader = threading.Thread(
        name="grade", daemon=True,
        target=lambda: graded.update(analyzer.grade_move(START, "e2e4", depth=8)))

    def on_search(n):
        if n == 1:                      # the review's first position
            grader.start()
            while not engine._SHARED_LOCK.waiting:
                assert grader.is_alive()

    fake = FakeSearch(on_search)
    monkeypatch.setattr(analyzer, "_open", lambda **kw: fake)
    out = {}
    reviewer = threading.Thread(
        name="review", daemon=True,
        target=lambda: out.update(analyzer.review_game(parse_game(raw_game(), "alice"), depth=8)))
    reviewer.start()
    reviewer.join(WAIT)
    grader.join(WAIT)
    # 7 plies: 7 positions to search (the last one is checkmate).
    assert fake.callers == ["review", "grade", "grade"] + ["review"] * 6
    assert len(out["moves"]) == 7
    assert graded["cls"]


def test_engine_lock_is_released_after_a_failed_search(analyzer, monkeypatch):
    def fail(n):
        raise chess.engine.EngineTerminatedError("died")

    engines = [FakeSearch(fail), FakeSearch()]
    monkeypatch.setattr(analyzer, "_open", lambda **kw: engines.pop(0))
    with pytest.raises(chess.engine.EngineError):
        analyzer.review_game(parse_game(raw_game(), "alice"), depth=8)
    assert analyzer.grade_move(START, "e2e4", depth=8).get("error") is None


def test_no_new_engine_is_started_during_shutdown(analyzer, monkeypatch):
    """A review between positions must not respawn the engine after the exit
    hook closed it: the engine's own thread would keep the process alive."""
    monkeypatch.setattr(analyzer, "_open", lambda **kw: FakeSearch())
    analyzer.grade_move(START, "e2e4", depth=8)
    engine._close_shared_engine()
    assert analyzer.grade_move(START, "e2e4", depth=8)["engine_failed"]
    assert engine._SHARED_ENGINE is None
