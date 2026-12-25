"""One report downloads only so much, and only so many games stay in memory.
Nothing here reaches chess.com: a server on this machine stands in for it."""
import copy
import gzip
import json
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

import app as app_module
from chessstats import chesscom
from chessstats.cache import BoundedTTLCache
from conftest import raw_game


def game(uuid, time_class="blitz"):
    return dict(raw_game(), uuid=uuid, time_class=time_class, rules="chess")


class FakeChessCom:
    """Serves `months`, oldest first, as {"2026/01": [games]}; replies are compressed."""

    def __init__(self):
        self.months, self.asked = {}, []
        self.plain_bytes = self.sent = 0        # month replies of this size; how much went out
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.removeprefix("/pub/player/alice")
                fake.asked.append(path)
                if path.startswith("/games/20") and fake.plain_bytes:
                    return self.send_plain()
                if path == "/games/archives":
                    data = {"archives": [f"{fake.url}/player/alice/games/{m}" for m in fake.months]}
                elif path.startswith("/games/"):
                    data = {"games": fake.months[path.removeprefix("/games/")]}
                else:
                    data = {"username": "alice"}
                body = gzip.compress(json.dumps(data).encode())
                self.send_response(200)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:         # the client stopped reading
                    pass

            def send_plain(self):
                self.send_response(200)
                self.send_header("Content-Length", str(fake.plain_bytes))
                self.end_headers()
                try:
                    while fake.sent < fake.plain_bytes:
                        self.wfile.write(b" " * 65536)
                        fake.sent += 65536
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/pub"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def months_read(self):
        return [p.removeprefix("/games/") for p in self.asked if p.startswith("/games/20")]


@pytest.fixture
def site(monkeypatch):
    fake = FakeChessCom()
    monkeypatch.setattr(chesscom, "BASE", fake.url)
    monkeypatch.setattr(app_module, "client", chesscom.ChessComClient())
    monkeypatch.setattr(app_module, "_CACHE", BoundedTTLCache(9, ttl=600))
    monkeypatch.setattr(app_module, "_GAMES", BoundedTTLCache(9, ttl=600))
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def api():
    return TestClient(app_module.app)


def report(api, **params):
    return api.get("/api/report", params={"username": "alice", **params})


def size(games):
    return len(json.dumps({"games": games}))


def test_report_stops_after_its_share_of_downloads_and_says_how_far_it_got(site, api, monkeypatch):
    for m in range(1, 7):
        site.months[f"2026/0{m}"] = [game(f"{m}-{i}") for i in range(9)] + [game(f"{m}-r", "rapid")]
    monkeypatch.setattr(chesscom, "MAX_SEARCH_BYTES", int(size(site.months["2026/06"]) * 2.5))
    r = report(api, time_class="rapid")
    assert r.status_code == 200
    assert site.months_read == ["2026/06", "2026/05", "2026/04"]
    assert r.json()["meta"]["games_analyzed"] == 3
    assert r.json()["meta"]["searched_back_to"] == "2026-04"


def test_report_that_found_enough_says_nothing(site, api, monkeypatch):
    site.months = {"2026/01": [game(f"a-{i}") for i in range(9)],
                   "2026/02": [game(f"b-{i}") for i in range(9)]}
    monkeypatch.setattr(chesscom, "MAX_SEARCH_BYTES", 1)
    assert report(api, limit=9).json()["meta"]["searched_back_to"] is None      # found them all
    monkeypatch.setattr(chesscom, "MAX_SEARCH_BYTES", 10**9)
    assert report(api, limit=60).json()["meta"]["searched_back_to"] is None     # no more to read
    assert report(api, limit=60).json()["meta"]["games_analyzed"] == 18


def test_no_games_within_the_limit_is_explained(site, api, monkeypatch):
    site.months = {"2025/12": [game("r", "rapid")], "2026/01": [game("b")]}
    monkeypatch.setattr(chesscom, "MAX_SEARCH_BYTES", 1)
    r = report(api, time_class="rapid")
    assert r.status_code == 404
    assert "back to 2026-01" in r.json()["detail"]


def test_month_that_is_too_large_ends_the_search(site, api, monkeypatch):
    site.months = {"2026/01": [game(f"a-{i}") for i in range(200)],
                   "2026/02": [game(f"b-{i}") for i in range(5)]}
    monkeypatch.setattr(chesscom, "MAX_REPLY_BYTES", size(site.months["2026/01"]) - 1)
    r = report(api)
    assert r.status_code == 200
    assert r.json()["meta"]["games_analyzed"] == 5
    assert r.json()["meta"]["searched_back_to"] == "2026-02"
    # The size counts after unpacking: this reply is far smaller on the wire.
    assert len(gzip.compress(json.dumps(site.months["2026/01"]).encode())) < chesscom.MAX_REPLY_BYTES / 10


def test_newest_month_too_large_is_a_clear_error(site, api, monkeypatch):
    site.months = {"2026/01": [game(f"a-{i}") for i in range(200)]}
    monkeypatch.setattr(chesscom, "MAX_REPLY_BYTES", 20_000)
    r = report(api)
    assert r.status_code == 502
    assert "too large" in r.json()["detail"]


def test_too_large_reply_is_dropped_while_it_downloads(site, api, monkeypatch):
    site.months, site.plain_bytes = {"2026/01": []}, 64 * 2**20
    monkeypatch.setattr(chesscom, "MAX_REPLY_BYTES", 20_000)
    assert report(api).status_code == 502
    assert 0 < site.sent < site.plain_bytes / 2     # some is on its way in socket buffers


def test_looking_up_a_review_has_the_same_limit(site, api, monkeypatch):
    for m in range(1, 7):
        site.months[f"2026/0{m}"] = [game(f"{m}-{i}") for i in range(9)]
    monkeypatch.setattr(chesscom, "MAX_SEARCH_BYTES", int(size(site.months["2026/06"]) * 1.5))
    found = app_module.client.recent_games("alice", limit=300, until_uuid="1-0")
    assert site.months_read == ["2026/06", "2026/05"]
    assert found.searched_back_to == "2026-05"


def test_ordinary_players_stay_within_the_limits():
    """Real games take about 4.2 KB each. Twenty years of 45 games a month, and
    a month with 150 games a day, must both fit."""
    assert 20 * 12 * 45 * 4200 < chesscom.MAX_SEARCH_BYTES <= 60_000_000
    assert 30 * 150 * 4200 < chesscom.MAX_REPLY_BYTES <= 25_000_000


# -- the games kept for reviews ----------------------------------------------

def test_cache_also_limits_what_its_entries_add_up_to():
    c = BoundedTTLCache(10, ttl=60, max_weight=100, weigh=len)
    c.set("a", "x" * 40)
    c.set("b", "x" * 40)
    assert c.get("a")               # b is now the least recently used
    c.set("c", "x" * 40)
    assert c.get("b") is None and c.get("a") and c.get("c")
    c.set("a", "x" * 10)            # replaced, not added
    c.set("d", "x" * 50)
    assert len(c) == 3
    c.set("big", "x" * 500)         # the newest entry always stays
    assert len(c) == 1 and c.get("big")


def test_kept_games_are_counted_not_only_players():
    assert app_module._GAMES.max_weight == 3000
    kept = copy.copy(app_module._GAMES)         # its limits, without other tests' games
    kept._data = OrderedDict()
    for n in range(20):
        games = {str(i): {} for i in range(300)}
        kept.set(n, (games, []))
    assert len(kept) == 10


def test_only_games_the_background_run_can_use_are_kept_parsed(site, api, monkeypatch):
    monkeypatch.setattr(app_module, "WARM_THRESHOLD", 4)
    site.months = {"2026/01": [game(f"a-{i}") for i in range(12)]}
    report(api)
    raw, parsed = app_module._GAMES.get("alice")
    assert len(raw) == 12 and [g.uuid for g in parsed] == ["a-11", "a-10", "a-9", "a-8"]
