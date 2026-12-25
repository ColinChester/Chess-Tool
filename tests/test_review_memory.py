"""A review that is opened again reuses what Stockfish said the first time."""
import threading

import chess
import chess.engine
import pytest

from chessstats import engine
from chessstats.pgn import parse_game
from conftest import SCHOLARS_MATE_PGN, raw_game

SEARCHES = 7        # 7 plies: 8 positions, and the last one is checkmate


class DriftingEngine:
    """Like Stockfish with a warm hash: asked again, it answers differently."""

    def __init__(self, on_search=lambda n: None):
        self.fens, self.on_search = [], on_search

    def analyse(self, board, limit):
        self.fens.append(board.fen())
        self.on_search(len(self.fens))
        score = (chess.engine.Mate(1) if board.ply() == 6 else
                 chess.engine.Cp(len(self.fens) * 45 * (-1) ** board.ply()))
        return {"score": chess.engine.PovScore(score, chess.WHITE),
                "pv": list(board.legal_moves)[:1]}

    def close(self):
        pass


@pytest.fixture
def analyzer(monkeypatch):
    monkeypatch.setattr(engine, "_SHARED_ENGINE", None)
    monkeypatch.setattr(engine, "_SHARED_CLOSED", False)
    return engine.EngineAnalyzer("fake")


@pytest.fixture
def fake(analyzer, monkeypatch):
    fake = DriftingEngine()
    monkeypatch.setattr(analyzer, "_open", lambda **kw: fake)
    return fake


def game(player="alice", pgn=SCHOLARS_MATE_PGN, **extra):
    return parse_game(raw_game(pgn, **extra), player)


def test_opening_a_review_again_needs_no_searches(analyzer, fake):
    first = analyzer.review_game(game(), depth=8)
    assert len(fake.fens) == SEARCHES
    assert analyzer.review_game(game(), depth=8) == first
    assert len(fake.fens) == SEARCHES


def test_remembered_review_is_still_written_for_the_person_asking(analyzer, fake, monkeypatch):
    """The opponent, another rating and another focus habit share the searches,
    and get what they would have got from a fresh review with those results."""
    def beginner():
        g = game("bob")
        g.user_rating = 700
        return g

    asks = [(game("bob"), None), (beginner(), None), (game("bob"), "walked_into_mate")]
    analyzer.review_game(game(), depth=8)
    remembered = [analyzer.review_game(g, depth=8, focus_cause=focus) for g, focus in asks]
    assert len(fake.fens) == SEARCHES
    for (g, focus), review in zip(asks, remembered):
        fake.fens.clear()
        monkeypatch.setattr(engine, "_REVIEW_EVALS", engine.BoundedTTLCache(9, ttl=99))
        assert analyzer.review_game(g, depth=8, focus_cause=focus) == review
        assert len(fake.fens) == SEARCHES
    assert remembered[0]["user_color"] == "black" and remembered[1]["beginner"]


def test_other_moves_or_another_depth_are_searched(analyzer, fake):
    """Even when chess.com gives two games the same id."""
    analyzer.review_game(game(), depth=8)
    analyzer.review_game(game(), depth=9)
    assert len(fake.fens) == 2 * SEARCHES
    other = analyzer.review_game(game(pgn=SCHOLARS_MATE_PGN.replace("Nf6", "a6")), depth=8)
    assert len(fake.fens) == 3 * SEARCHES
    assert other["moves"][5]["san"] == "a6"


def test_second_request_joins_a_review_that_is_running(analyzer, monkeypatch):
    out = {}

    def review(name):
        out[name] = analyzer.review_game(game(), depth=8)

    second = threading.Thread(target=review, args=("second",), daemon=True)

    def on_search(n):
        if n == 3:
            second.start()
            while not engine._SHARED_LOCK.waiting:
                assert second.is_alive()

    fake = DriftingEngine(on_search)
    monkeypatch.setattr(analyzer, "_open", lambda **kw: fake)
    first = threading.Thread(target=review, args=("first",), daemon=True)
    first.start()
    first.join(10)
    second.join(10)
    assert len(fake.fens) == len(set(fake.fens)) == SEARCHES
    assert out["first"] == out["second"]


def test_failed_review_is_not_remembered_as_finished(analyzer, monkeypatch):
    """The next try keeps the positions that worked and searches the rest."""
    def fail(n):
        if n == 3:
            raise chess.engine.EngineTerminatedError("died")

    engines = [DriftingEngine(fail), DriftingEngine()]
    second = engines[1]
    monkeypatch.setattr(analyzer, "_open", lambda **kw: engines.pop(0))
    with pytest.raises(chess.engine.EngineError):
        analyzer.review_game(game(), depth=8)
    assert len(analyzer.review_game(game(), depth=8)["moves"]) == 7
    assert len(second.fens) == SEARCHES - 2


def test_whole_line_and_mate_survive_being_remembered(analyzer, monkeypatch):
    """Against literal values: comparing two reviews would miss a loss in both."""
    line = "g7h8q c7c6 h8g7 c6c5 g7g6 c5c4 g6g5"

    class Promotes(DriftingEngine):
        def analyse(self, board, limit):
            found = super().analyse(board, limit)
            if board.ply() == 8:        # White can take the h8 rook and promote
                found = {"score": chess.engine.PovScore(chess.engine.Mate(3), chess.WHITE),
                         "pv": [chess.Move.from_uci(m) for m in line.split()]}
            return found

    fake = Promotes()
    monkeypatch.setattr(analyzer, "_open", lambda **kw: fake)
    g = game(pgn="1. h4 a6 2. h5 b6 3. h6 b5 4. hxg7 b4 5. a3 *")
    for _ in range(2):
        move = analyzer.review_game(g, depth=8)["moves"][8]
        assert move["best_san"] == "gxh8=Q"
        assert move["best_line_uci"] == line.split()[:6]
        assert "mate in 3" in move["explanation"]
    assert len(fake.fens) == 10


def test_only_so_many_reviews_are_remembered():
    for depth in range(150):
        engine._review_evals([], depth)
    assert len(engine._REVIEW_EVALS) == 100
    assert engine._REVIEW_EVALS.ttl == 1800
