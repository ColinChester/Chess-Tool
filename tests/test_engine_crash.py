"""A Stockfish that dies while grading a mistake card says nothing about the
move, so the answer must not count as a miss.

No Stockfish: a small UCI script exits when it is given its settings, or when
asked to search.
"""
from __future__ import annotations

import sys

import chess
import pytest
from fastapi.testclient import TestClient

import app as app_module
from chessstats import engine, profile, progress

START = chess.STARTING_FEN
CRASHING_UCI = """#!{python}
import os, sys
for line in sys.stdin:
    if line.strip() == "uci":
        print("id name Fake\\noption name Threads type spin default 1 min 1 max 1024\\n"
              "option name Hash type spin default 16 min 1 max 65536\\nuciok", flush=True)
    elif line.strip() == "isready":
        print("readyok", flush=True)
    elif line.startswith({crash_on!r}):
        os._exit(1)
"""


@pytest.fixture(params=["setoption", "go"])
def client(request, monkeypatch, tmp_path):
    path = tmp_path / "engine"
    path.write_text(CRASHING_UCI.format(python=sys.executable, crash_on=request.param))
    path.chmod(0o755)
    monkeypatch.setattr(engine, "_SHARED_ENGINE", None)
    monkeypatch.setattr(engine, "_SHARED_CLOSED", False)
    monkeypatch.setattr(engine.EngineAnalyzer, "create", classmethod(
        lambda cls, depth=8, max_games=30: cls(str(path), depth, max_games)))
    yield TestClient(app_module.app)
    if engine._SHARED_ENGINE is not None:
        engine._SHARED_ENGINE.close()


def _says_so(reply):
    assert reply.status_code == 503, reply.text
    detail = reply.json()["detail"]
    assert "Stockfish" in detail and "try again" in detail


def test_server_progress_keeps_the_card_when_stockfish_crashes(client):
    profile.add_cards("a", [{
        "fen": START, "played_uci": "a2a3", "played_san": "a3", "best_uci": "e2e4",
        "best_san": "e4", "loss": 150, "cause": None, "what": None, "ask": None, "ply": 1}])
    card = profile.due_cards("a")[0]
    profile.answer_card("a", card["card_id"], True)     # a level a miss would take away
    card = profile.get_card("a", card["card_id"])
    assert card["level"] == 1

    body = {"username": "a", "card_id": card["card_id"], "uci": "d2d4"}
    _says_so(client.post("/api/trainer/answer", json=body))
    assert profile.get_card("a", card["card_id"]) == card
    # The card's own move is right whether or not Stockfish answers.
    d = client.post("/api/trainer/answer", json={**body, "uci": "e2e4"}).json()
    assert (d["correct"], d["graded_by"], d["level"]) == (True, "answer", 2)


def test_browser_progress_gets_no_new_schedule_when_stockfish_crashes(client, monkeypatch):
    monkeypatch.setenv("PROGRESS_STORE", "browser")
    body = {"uci": "d2d4", "card": {"card_id": progress.card_id(START, "a2a3"), "fen": START,
                                    "best_uci": "e2e4", "what": None, "level": 3}}
    _says_so(client.post("/api/progress/answer", json=body))
    d = client.post("/api/progress/answer", json={**body, "uci": "e2e4"}).json()
    assert (d["correct"], d["graded_by"], d["level"]) == (True, "answer", 4)
