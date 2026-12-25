"""The Board tab's endpoints (/api/board/validate and /api/board/move)."""
import chess
import pytest
from fastapi.testclient import TestClient

import app as app_module


@pytest.fixture
def client():
    return TestClient(app_module.app)


START = chess.STARTING_FEN
FOOLS_MATE_SETUP = "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq - 0 2"


def test_validate_start_position(client):
    r = client.get("/api/board/validate", params={"fen": START})
    assert r.status_code == 200
    body = r.json()
    assert body["valid"] is True
    assert body["turn"] == "white"
    assert body["game_over"] is None
    assert body["engine_available"] is False


@pytest.mark.parametrize("fen,reason", [
    ("not a fen at all", "Could not read that FEN."),
    ("8/8/8/8/8/8/8/4K3 w - - 0 1", "Black needs a king."),
    ("4k3/8/8/8/8/8/8/8 w - - 0 1", "White needs a king."),
    ("P3k3/8/8/8/8/8/8/4K3 w - - 0 1", "Pawns can't stand on the first or eighth rank."),
])
def test_validate_rejects_bad_positions(client, fen, reason):
    body = client.get("/api/board/validate", params={"fen": fen}).json()
    assert body == {"valid": False, "reason": reason}


def test_validate_reports_finished_game(client):
    mated = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"
    body = client.get("/api/board/validate", params={"fen": mated}).json()
    assert body["valid"] is True
    assert body["game_over"]["winner"] == "black"
    assert body["game_over"]["reason"] == "checkmate"


def test_move_applies_legal_move(client):
    r = client.get("/api/board/move", params={"fen": START, "move": "e2e4"})
    assert r.status_code == 200
    body = r.json()
    assert body["san"] == "e4"
    assert body["uci"] == "e2e4"
    assert body["turn"] == "black"
    assert body["new_fen"].startswith("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b")
    assert body["check"] is False
    assert body["game_over"] is None
    assert body["graded"] is False  # engine forced off in tests


def test_move_detects_checkmate(client):
    body = client.get("/api/board/move",
                      params={"fen": FOOLS_MATE_SETUP, "move": "d8h4"}).json()
    assert body["san"] == "Qh4#"
    assert body["check"] is True
    assert body["game_over"]["text"] == "Checkmate — Black wins!"


def test_move_auto_promotes_to_queen(client):
    fen = "8/4P3/8/8/8/8/k7/4K3 w - - 0 1"
    body = client.get("/api/board/move", params={"fen": fen, "move": "e7e8"}).json()
    assert body["uci"] == "e7e8q"
    assert body["san"] == "e8=Q"


def test_move_handles_castling(client):
    fen = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
    body = client.get("/api/board/move", params={"fen": fen, "move": "e1g1"}).json()
    assert body["san"] == "O-O"
    assert body["new_fen"].startswith("r3k2r/8/8/8/8/8/8/R4RK1 b kq")


@pytest.mark.parametrize("params,status,detail", [
    ({"fen": START, "move": "e2e5"}, 422, "That isn't a legal move here."),
    ({"fen": START, "move": "0000"}, 422, "That isn't a legal move here."),
    ({"fen": START, "move": "P@e4"}, 422, "That isn't a legal move here."),
    ({"fen": START, "move": "zzzz"}, 422, "Could not read that move."),
    ({"fen": "garbage fen string", "move": "e2e4"}, 422, "Could not read that position."),
    ({"fen": "8/8/8/8/8/8/8/4K3 w - - 0 1", "move": "e1e2"}, 422, "Black needs a king."),
    ({"fen": "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3",
      "move": "e1f2"}, 409, "The game is already over."),
])
def test_move_errors(client, params, status, detail):
    r = client.get("/api/board/move", params=params)
    assert r.status_code == status
    assert r.json()["detail"] == detail


def test_move_requires_params(client):
    assert client.get("/api/board/move", params={"fen": START}).status_code == 422


def test_legal_moves_start_position(client):
    r = client.get("/api/board/legal", params={"fen": START})
    assert r.status_code == 200
    body = r.json()
    assert len(body["moves"]) == 20
    assert "e2e4" in body["moves"] and "g1f3" in body["moves"]
    assert body["check"] is None


def test_legal_moves_report_check_and_collapse_promotions(client):
    # White king on e1 is in check from the rook on e8; the b7 pawn can promote.
    fen = "4r2k/1P6/8/8/8/8/8/4K3 w - - 0 1"
    body = client.get("/api/board/legal", params={"fen": fen}).json()
    assert body["check"] == "e1"
    assert "b7b8" not in body["moves"]          # promoting doesn't answer the check
    assert all(len(m) == 4 for m in body["moves"])
    fen2 = "7k/1P6/8/8/8/8/8/4K3 w - - 0 1"
    moves = client.get("/api/board/legal", params={"fen": fen2}).json()["moves"]
    assert moves.count("b7b8") == 1


def test_legal_moves_bad_input(client):
    assert client.get("/api/board/legal", params={"fen": "garbage garbage"}).status_code == 422
    body = client.get("/api/board/legal", params={"fen": "8/8/8/8/8/8/8/4K3 w - - 0 1"}).json()
    assert body == {"moves": [], "check": None}
