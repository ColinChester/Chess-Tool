"""Per-client rate limits for a public deployment.

Each API route belongs to a group with its own budget per client per minute:
reports (they call chess.com and start background engine work), engine
routes (each one runs Stockfish), and the rest of the API (cheap reads and the
page's polling). Static files and the page itself are never limited."""
import chess
import pytest
from fastapi.testclient import TestClient

import app as app_module
from chessstats import ratelimit
from chessstats.ratelimit import RateLimiter, group_for


@pytest.fixture
def client():
    return TestClient(app_module.app)


def test_routes_are_grouped():
    assert group_for("/api/report") == "report"
    for path in ("/api/review", "/api/practice/grade", "/api/board/move",
                 "/api/trainer/answer"):
        assert group_for(path) == "engine"
    for path in ("/api/deep-job", "/api/engine-status", "/api/board/legal",
                 "/api/board/validate", "/api/practice", "/api/trainer/due"):
        assert group_for(path) == "api"
    for path in ("/", "/static/app.js", "/favicon.ico"):
        assert group_for(path) is None


def test_limiter_allows_up_to_the_limit_then_refuses():
    t = [1000.0]
    rl = RateLimiter({"engine": 3}, clock=lambda: t[0])
    assert [rl.check("1.2.3.4", "engine")[0] for _ in range(3)] == [True] * 3
    allowed, retry = rl.check("1.2.3.4", "engine")
    assert allowed is False and 1 <= retry <= 60
    # Another client has its own budget.
    assert rl.check("5.6.7.8", "engine")[0] is True
    # The window slides: a minute later the first client may go again.
    t[0] += 60.5
    assert rl.check("1.2.3.4", "engine")[0] is True


def test_zero_disables_a_group():
    rl = RateLimiter({"engine": 0})
    assert all(rl.check("1.2.3.4", "engine")[0] for _ in range(1000))


def test_tracked_clients_are_capped():
    rl = RateLimiter({"api": 5}, max_clients=10)
    for i in range(50):
        rl.check(f"10.0.0.{i}", "api")
    assert len(rl) <= 10


def test_endpoint_answers_429_with_retry_after(client, monkeypatch):
    monkeypatch.setattr(app_module, "RATE_LIMITER", RateLimiter({"engine": 2}))
    params = {"fen": chess.STARTING_FEN, "move": "e2e4"}
    assert client.get("/api/board/move", params=params).status_code == 200
    assert client.get("/api/board/move", params=params).status_code == 200
    r = client.get("/api/board/move", params=params)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1
    assert "Too many requests" in r.json()["detail"]
    # Other groups and the page itself are unaffected.
    assert client.get("/api/board/legal", params={"fen": chess.STARTING_FEN}).status_code == 200
    assert client.get("/").status_code == 200


def test_client_ip_ignores_forwarded_header_by_default():
    assert ratelimit.client_ip("9.9.9.9", "1.1.1.1, 2.2.2.2", trusted_proxies=0) == "9.9.9.9"


def test_client_ip_behind_trusted_proxies():
    # One proxy hop: the address that proxy saw is the last entry it appended.
    assert ratelimit.client_ip("10.0.0.1", "6.6.6.6, 1.1.1.1", trusted_proxies=1) == "1.1.1.1"
    # Two hops: skip the inner proxy's entry too.
    assert ratelimit.client_ip("10.0.0.1", "6.6.6.6, 1.1.1.1, 10.0.0.2", trusted_proxies=2) == "1.1.1.1"
    # Header shorter than claimed: fall back to the leftmost entry, never the proxy.
    assert ratelimit.client_ip("10.0.0.1", "1.1.1.1", trusted_proxies=3) == "1.1.1.1"
    assert ratelimit.client_ip("10.0.0.1", None, trusted_proxies=1) == "10.0.0.1"


def test_limits_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENGINE", "7")
    monkeypatch.setenv("RATE_LIMIT_API", "0")
    monkeypatch.setenv("RATE_LIMIT_REPORT", "nonsense")
    limits = ratelimit.limits_from_env()
    assert limits["engine"] == 7
    assert limits["api"] == 0
    assert limits["report"] == ratelimit.DEFAULT_LIMITS["report"]
