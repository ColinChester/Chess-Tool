"""Move grading must reject positions Stockfish can't search.

python-chess passes any position straight to the engine, and Stockfish can
crash or answer with nonsense on a board with no king or with the side not to
move in check. /api/practice/grade took a raw FEN with no such check, so those
positions came back as a server error. Every grading caller now gets a clean
error before the engine is touched."""
import chess.engine
import pytest
from fastapi.testclient import TestClient

import app as app_module
from chessstats.engine import EngineAnalyzer

NO_BLACK_KING = "8/8/8/8/8/8/8/4K3 w - - 0 1"
OPPOSITE_CHECK = "4k3/4Q3/8/8/8/8/8/4K3 w - - 0 1"  # black is in check, white to move
PAWN_ON_BACKRANK = "P3k3/8/8/8/8/8/8/4K3 w - - 0 1"
CHECKMATED = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"


class NoEngine:
    """Fails the test if anything tries to use Stockfish."""
    def __enter__(self):
        raise AssertionError("the engine should not be called for this position")

    def __exit__(self, *exc):
        return False


@pytest.fixture
def analyzer():
    a = object.__new__(EngineAnalyzer)
    a.depth, a.max_games = 12, 30
    a._chess_engine = chess.engine
    a._shared_engine = lambda: NoEngine()
    return a


@pytest.mark.parametrize("fen,error", [
    (NO_BLACK_KING, "Black needs a king."),
    (OPPOSITE_CHECK, "The side not to move is in check"),
    (PAWN_ON_BACKRANK, "Pawns can't stand on the first or eighth rank."),
    (CHECKMATED, "The game is already over."),
])
def test_grade_move_rejects_unplayable_positions(analyzer, fen, error):
    result = analyzer.grade_move(fen, "e1e2")
    assert result["error"].startswith(error)
    assert result.get("invalid_position") is True


def test_grade_move_still_reports_unreadable_fen(analyzer):
    assert analyzer.grade_move("not a fen at all", "e2e4")["error"] == "Could not read that position."


@pytest.mark.parametrize("uci", ["0000", "P@e4"])
def test_grade_move_rejects_null_and_drop_moves(analyzer, uci):
    result = analyzer.grade_move("4k3/8/8/8/8/8/4P3/4K3 w - - 0 1", uci)
    assert result == {"error": "That isn't a legal move here.", "illegal": True}


@pytest.fixture
def client(monkeypatch, analyzer):
    monkeypatch.setattr(EngineAnalyzer, "create", classmethod(lambda cls, *a, **k: analyzer))
    return TestClient(app_module.app)


@pytest.mark.parametrize("fen", [NO_BLACK_KING, OPPOSITE_CHECK, PAWN_ON_BACKRANK, CHECKMATED])
def test_practice_grade_answers_422_not_500(client, fen):
    r = client.get("/api/practice/grade", params={"fen": fen, "move": "e1e2"})
    assert r.status_code == 422
    assert r.json()["detail"]


@pytest.mark.parametrize("move", ["0000", "P@e4"])
def test_practice_grade_rejects_null_and_drop_moves_with_422(client, move):
    r = client.get("/api/practice/grade",
                   params={"fen": "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1", "move": move})
    assert r.status_code == 422
    assert r.json()["detail"] == "That isn't a legal move here."


def test_practice_grade_turns_an_engine_failure_into_503(monkeypatch, client, analyzer):
    class Dies:
        def __enter__(self):
            raise chess.engine.EngineTerminatedError("engine process died")

        def __exit__(self, *exc):
            return False

    analyzer._shared_engine = lambda: Dies()
    r = client.get("/api/practice/grade",
                   params={"fen": "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1", "move": "e2e4"})
    assert r.status_code == 503
