"""A background run makes way for a game review, which someone is waiting for."""
import threading

import chess
import chess.engine
import pytest

import app as app_module
from chessstats import engine
from test_engine_limits import WAIT, FakeProcess, api, drain, report, sf, status  # noqa: F401


class Review:
    """A review of one of a's games that stays at its first search until told."""

    def __init__(self, api, monkeypatch, fails=False):
        self.searching, self.go_on, self.code = threading.Event(), threading.Event(), None

        def search(analyzer, process, board, depth):
            self.searching.set()
            assert self.go_on.wait(WAIT)
            if fails:
                raise chess.engine.EngineTerminatedError("died")
            return {"score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE), "pv": []}

        def ask():
            self.code = api.get("/api/review", params={"username": "a", "uuid": "a-1"}).status_code

        monkeypatch.setattr(engine, "_SHARED_ENGINE", None)
        monkeypatch.setattr(engine.EngineAnalyzer, "_search", search)
        self.thread = threading.Thread(target=ask, daemon=True)
        self.thread.start()
        assert self.searching.wait(WAIT)

    def finish(self):
        self.go_on.set()
        self.thread.join(WAIT)
        return self.code


@pytest.fixture
def open_review(api, sf, monkeypatch):  # noqa: F811
    """Starts a Review, and ends it even if the test fails halfway."""
    opened = []

    def start(fails=False):
        opened.append(Review(api, monkeypatch, fails))
        return opened[-1]

    yield start
    for review in opened:
        review.finish()


def test_background_run_stops_and_closes_its_engine(api, sf, open_review, monkeypatch):  # noqa: F811
    closed = threading.Event()
    monkeypatch.setattr(FakeProcess, "quit", lambda self: closed.set())
    report(api, "a")
    assert sf.next_started() == "a-0"
    review = open_review()
    sf.gate("a").set()
    assert closed.wait(WAIT)
    drain()
    assert sf.order == ["a-0"]
    assert status(api, "a")["state"] == "idle"      # so the page hides its badge
    assert review.finish() == 200


@pytest.mark.parametrize("fails,code", [(False, 200), (True, 503)])
def test_background_runs_carry_on_after_the_review(api, sf, open_review, fails, code):  # noqa: F811
    report(api, "a")
    sf.next_started()
    review = open_review(fails)
    sf.gate("a").set()
    drain()
    assert review.finish() == code
    assert not engine.review_running()
    app_module._warm_async("a", app_module._GAMES.get("a")[1])
    drain()
    assert sf.order == ["a-0", "a-1"]


def test_deep_report_is_not_cut_short_by_a_review(api, sf, open_review):  # noqa: F811
    report(api, "a", deep=True)
    assert sf.next_started() == "a-0"
    review = open_review()
    sf.gate("a").set()
    drain()
    assert sf.order == ["a-0", "a-1"]
    assert review.finish() == 200


def test_no_background_run_starts_during_a_review(api, sf, open_review):  # noqa: F811
    """Neither one that was already waiting nor one for a new report."""
    report(api, "a")
    sf.next_started()
    report(api, "b")
    assert status(api, "b")["state"] == "queued"
    review = open_review()
    for user in "abc":
        sf.gate(user).set()
    drain()
    report(api, "c")
    drain()
    assert sf.order == ["a-0"]
    assert review.finish() == 200
