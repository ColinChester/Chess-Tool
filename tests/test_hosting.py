"""Tests for the public-hosting changes: capped caches, background Deep jobs,
and the configurable chess.com contact.

Run:  pip install -r requirements-dev.txt && pytest
The Deep-job test needs Stockfish (set STOCKFISH_PATH or put it on PATH) and
is skipped without it, as in CI. It undoes conftest's engine-off fixture. No
network access is needed: chess.com is faked.
"""
from __future__ import annotations

import random
import time

import chess
import pytest
from fastapi.testclient import TestClient

import app as app_module
from chessstats import chesscom, engine
from chessstats.cache import BoundedTTLCache

USER = "tester"

# The real factory, captured before conftest's autouse fixture stubs it out.
_REAL_ENGINE_CREATE = engine.EngineAnalyzer.__dict__["create"]


def _random_game(seed: int, plies: int = 24) -> dict:
    rng = random.Random(seed)
    board = chess.Board()
    sans = []
    for _ in range(plies):
        moves = list(board.legal_moves)
        if not moves:
            break
        mv = rng.choice(moves)
        sans.append(board.san(mv))
        board.push(mv)
    body = " ".join(
        (f"{i // 2 + 1}. " if i % 2 == 0 else "") + s for i, s in enumerate(sans)
    )
    user_white = seed % 2 == 0
    me = {"username": USER, "rating": 1500, "result": "win" if seed % 3 else "resigned"}
    opp = {"username": f"opp{seed}", "rating": 1480,
           "result": "resigned" if seed % 3 else "win"}
    return {
        "uuid": f"game-{seed}",
        "url": f"https://www.chess.com/game/live/{seed}",
        "pgn": f'[Event "Live Chess"]\n[ECO "A00"]\n\n{body} *\n',
        "end_time": 1_700_000_000 + seed,
        "time_class": "blitz",
        "time_control": "300",
        "rules": "chess",
        "rated": True,
        "white": me if user_white else opp,
        "black": opp if user_white else me,
    }


class FakeClient:
    def __init__(self, n_games: int = 6):
        self.games = [_random_game(i) for i in range(n_games)]
        self.calls = 0

    def profile(self, username):
        self.calls += 1
        if username.lower().startswith("missing"):
            raise chesscom.ChessComError("Not found")
        return {"username": username}

    def stats(self, username):
        return {}

    def recent_games(self, username, limit=60, time_classes=None):
        return [dict(g, white=self._rename(g["white"], username),
                     black=self._rename(g["black"], username))
                for g in self.games[:limit]]

    @staticmethod
    def _rename(side, username):
        return dict(side, username=username) if side["username"] == USER else side


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(engine, "CACHE_DIR", tmp_path / "engine")
    fake = FakeClient()
    monkeypatch.setattr(app_module, "client", fake)
    monkeypatch.setattr(app_module, "_CACHE", BoundedTTLCache(3, ttl=600))
    monkeypatch.setattr(app_module, "_GAMES", BoundedTTLCache(2, ttl=600))
    monkeypatch.setattr(app_module, "_JOBS", BoundedTTLCache(10, ttl=600))
    # Keep tests from starting background warmers that outlive them.
    monkeypatch.setattr(app_module, "_warm_async", lambda *a, **k: None)
    return TestClient(app_module.app), fake


# -- cache ------------------------------------------------------------------

def test_cache_evicts_least_recently_used():
    c = BoundedTTLCache(2, ttl=60)
    c.set("a", 1)
    c.set("b", 2)
    assert c.get("a") == 1      # touch a, so b is now oldest
    c.set("c", 3)
    assert c.get("b") is None
    assert c.get("a") == 1 and c.get("c") == 3
    assert len(c) == 2


def test_cache_expires_entries(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("chessstats.cache.time.time", lambda: now[0])
    c = BoundedTTLCache(5, ttl=10)
    c.set("a", 1)
    now[0] += 11
    assert c.get("a") is None
    c.set("b", 2)
    now[0] += 11
    c.set("c", 3)               # sweep drops expired b
    assert len(c) == 1


def test_report_caches_stay_capped(api):
    client, fake = api
    for i in range(6):
        r = client.get("/api/report", params={"username": f"user{i}", "limit": 5})
        assert r.status_code == 200, r.text
    assert len(app_module._CACHE) == 3
    assert len(app_module._GAMES) == 2
    # Cached report is served without hitting chess.com again.
    before = fake.calls
    client.get("/api/report", params={"username": "user5", "limit": 5})
    assert fake.calls == before


# -- chess.com contact --------------------------------------------------------

def test_user_agent_uses_configured_contact(monkeypatch):
    monkeypatch.setenv("CHESSCOM_CONTACT", "me@example.org")
    ua = chesscom.user_agent()
    assert "me@example.org" in ua
    assert "user@example.com" not in ua
    assert chesscom.ChessComClient().session.headers["User-Agent"] == ua


def test_user_agent_without_contact(monkeypatch):
    monkeypatch.delenv("CHESSCOM_CONTACT", raising=False)
    ua = chesscom.user_agent()
    assert ua.startswith("chess-stats/")
    assert "example.com" not in ua and "contact" not in ua


# -- background Deep jobs -----------------------------------------------------

needs_stockfish = pytest.mark.skipif(engine.stockfish_path() is None,
                                     reason="Stockfish not installed")


@needs_stockfish
def test_deep_report_runs_in_background(api, monkeypatch):
    client, _ = api
    monkeypatch.setattr(engine.EngineAnalyzer, "create", _REAL_ENGINE_CREATE)
    monkeypatch.setattr(app_module, "ENGINE_DEPTH", 6)
    params = {"username": USER, "limit": 5, "engine": "true"}

    r = client.get("/api/report", params=params)
    assert r.status_code == 200, r.text
    first = r.json()
    deep = first["meta"]["deep"]
    assert deep["status"] in ("queued", "running")
    assert deep["total"] == 5
    assert first["engine_used"] is False        # quick report came back first

    # Same request while running joins the same job rather than starting another.
    again = client.get("/api/report", params=params).json()
    assert again["meta"]["deep"]["job"] == deep["job"]

    deadline = time.time() + 120
    while True:
        s = client.get("/api/deep-job", params={"job": deep["job"]}).json()
        if s["status"] in ("done", "error") or time.time() > deadline:
            break
        time.sleep(0.5)
    assert s["status"] == "done", s
    assert s["cached"] == s["total"] == 5
    assert s["result"]["engine_used"] is True
    assert s["result"]["meta"]["engine_games"] == 5

    # Now everything is cached, so the next deep request answers directly.
    final = client.get("/api/report", params=params).json()
    assert final["engine_used"] is True
    assert "deep" not in final["meta"]


def test_unknown_deep_job_is_404(api):
    client, _ = api
    r = client.get("/api/deep-job", params={"job": "nope"})
    assert r.status_code == 404
