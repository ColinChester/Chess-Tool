"""Upstream error handling and cache-miss lookup for /api/review."""
import pytest
import requests
from fastapi.testclient import TestClient

import app as app_module
from chessstats.cache import BoundedTTLCache
from chessstats.chesscom import ChessComClient, GameList
from chessstats.engine import EngineAnalyzer
from conftest import raw_game


class FakeAnalyzer:
    def review_game(self, pg, depth=None, focus_cause=None):
        return {"uuid": pg.uuid, "moves": []}


@pytest.fixture
def review_api(monkeypatch):
    monkeypatch.setattr(EngineAnalyzer, "create", classmethod(lambda cls, *a, **k: FakeAnalyzer()))
    monkeypatch.setattr(app_module, "_GAMES", BoundedTTLCache(10, ttl=1800))
    return TestClient(app_module.app, raise_server_exceptions=False)


def test_review_returns_502_when_chesscom_errors(review_api, monkeypatch):
    class FailingClient:
        def recent_games(self, username, limit=60, time_classes=None, until_uuid=None):
            raise requests.HTTPError("500 Server Error")

    monkeypatch.setattr(app_module, "client", FailingClient())
    r = review_api.get("/api/review", params={"username": "alice", "uuid": "g-1"})
    assert r.status_code == 502
    assert "chess.com" in r.json()["detail"].lower()


def test_review_finds_older_game_after_cache_expires(review_api, monkeypatch):
    games = [dict(raw_game(), uuid=f"g-{i}") for i in range(200)]
    seen_limits = []

    class ManyGamesClient:
        def recent_games(self, username, limit=60, time_classes=None, until_uuid=None):
            seen_limits.append(limit)
            return games[:limit]

    monkeypatch.setattr(app_module, "client", ManyGamesClient())
    r = review_api.get("/api/review", params={"username": "alice", "uuid": "g-199"})
    assert r.status_code == 200
    assert r.json()["uuid"] == "g-199"
    assert seen_limits and all(lim <= 300 for lim in seen_limits)


def test_review_finds_a_filtered_reports_game_behind_many_others(review_api, monkeypatch):
    games = [dict(raw_game(), uuid=f"b-{i}", time_class="bullet") for i in range(400)]
    games.append(dict(raw_game(), uuid="r-0", time_class="rapid"))

    class MixedClient:
        def recent_games(self, username, limit=60, time_classes=None, until_uuid=None):
            return [g for g in games
                    if not time_classes or g["time_class"] in time_classes][:limit]

    monkeypatch.setattr(app_module, "client", MixedClient())
    r = review_api.get("/api/review", params={
        "username": "alice", "uuid": "r-0", "time_class": "blitz, rapid"})
    assert r.status_code == 200 and r.json()["uuid"] == "r-0"


def test_looking_up_a_game_stops_at_its_month(monkeypatch):
    client, read = ChessComClient(), []
    monkeypatch.setattr(client, "archives", lambda username: ["m1", "m2", "m3"])   # oldest first

    def month(url):
        read.append(url)
        return GameList(dict(raw_game(), uuid=f"{url}-{i}", rules="chess") for i in range(3))

    monkeypatch.setattr(client, "month", month)
    games = client.recent_games("alice", limit=300, until_uuid="m2-1")
    assert games[-1]["uuid"] == "m2-1" and read == ["m3", "m2"]
