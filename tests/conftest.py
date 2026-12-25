"""Shared fixtures. Tests never touch chess.com or Stockfish: the engine is
forced off so results are the same with or without a local binary."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chessstats import engine  # noqa: E402
from chessstats.cache import BoundedTTLCache  # noqa: E402
from chessstats.engine import EngineAnalyzer  # noqa: E402


@pytest.fixture(autouse=True)
def no_engine(monkeypatch):
    monkeypatch.setattr(EngineAnalyzer, "create", classmethod(lambda cls, *a, **k: None))


@pytest.fixture(autouse=True)
def no_remembered_reviews(monkeypatch):
    """The tests review the same few games with different fake engines."""
    real = engine._REVIEW_EVALS
    monkeypatch.setattr(engine, "_REVIEW_EVALS", BoundedTTLCache(real.max_entries, real.ttl))


@pytest.fixture(autouse=True)
def profile_db(monkeypatch, tmp_path):
    """Keep the player-profile store out of the repo: each test gets its own."""
    path = tmp_path / "profiles.sqlite3"
    monkeypatch.setenv("PROFILE_DB", str(path))
    monkeypatch.delenv("PROGRESS_STORE", raising=False)
    return path


SCHOLARS_MATE_PGN = """[Event "Live Chess"]
[Site "Chess.com"]
[White "alice"]
[Black "bob"]
[Result "1-0"]
[ECO "C20"]
[ECOUrl "https://www.chess.com/openings/Kings-Pawn-Opening-Wayward-Queen-Attack-2...Nc6-3.Bc4"]
[TimeControl "180+2"]
[Termination "alice won by checkmate"]

1. e4 {[%clk 0:03:00]} 1... e5 {[%clk 0:03:00]} 2. Qh5 {[%clk 0:02:55]} 2... Nc6 {[%clk 0:02:58.5]} 3. Bc4 {[%clk 0:02:50]} 3... Nf6 {[%clk 0:02:40]} 4. Qxf7# {[%clk 0:02:48]} 1-0
"""


def raw_game(pgn: str = SCHOLARS_MATE_PGN, *, white="alice", black="bob",
             white_result="win", black_result="checkmated", **extra) -> dict:
    """A chess.com-shaped game dict, as the public API returns it."""
    g = {
        "url": "https://www.chess.com/game/live/1",
        "uuid": "uuid-1",
        "pgn": pgn,
        "end_time": 1700000000,
        "time_class": "blitz",
        "time_control": "180+2",
        "rated": True,
        "white": {"username": white, "rating": 1500, "result": white_result},
        "black": {"username": black, "rating": 1480, "result": black_result},
    }
    g.update(extra)
    return g


@pytest.fixture
def client():
    import app as app_module
    from fastapi.testclient import TestClient
    return TestClient(app_module.app)


@pytest.fixture(autouse=True)
def fresh_rate_limits(monkeypatch):
    """Each test starts with empty rate-limit budgets at the default limits."""
    import app as app_module
    from chessstats.ratelimit import DEFAULT_LIMITS, RateLimiter
    monkeypatch.setattr(app_module, "RATE_LIMITER", RateLimiter(DEFAULT_LIMITS))
