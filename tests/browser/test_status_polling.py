"""Browser tests for the background-analysis badge and its /api/engine-status checks.

The page's clock is faked, so minutes of polling take no real time."""
from __future__ import annotations

import json

import pytest
from playwright.sync_api import expect

from .test_report import _make_report, _submit_username

TICK_MS = 4000


def _old(cached: int, *, warming: bool, total: int = 10, available: bool = True) -> dict:
    """A response without `state`, as the server on main sends it."""
    return {"available": available, "total": total, "cached": cached, "warming": warming}


def _new(state: str, cached: int = 0, total: int = 10) -> dict:
    """A response with `state` (PR #22)."""
    return {"available": state in ("running", "ready"), "state": state,
            "warming": state == "running", "total": total, "cached": cached}


class Status:
    """Answers /api/engine-status with `reply` and counts the requests."""

    def __init__(self, page):
        self.page = page
        self.reply: dict | None = None    # None: the request fails
        self.http_status = 200
        self.users: list[str] = []
        page.route("**/api/engine-status*", self._handle)

    def _handle(self, route):
        self.users.append(route.request.url.split("username=")[1])
        if self.reply is None:
            route.abort()
        else:
            route.fulfill(status=self.http_status, content_type="application/json",
                          body=json.dumps(self.reply))

    @property
    def count(self) -> int:
        return len(self.users)

    def ticks(self, n: int) -> int:
        """Let n polling intervals pass; returns how many requests they made."""
        before = self.count
        for _ in range(n):
            self.page.clock.run_for(TICK_MS)
            self.page.wait_for_timeout(40)   # real time, for the reply to land
        return self.count - before


@pytest.fixture
def status(page, stub_report):
    page.clock.install()
    page.reload()
    stub_report(_make_report())
    return Status(page)


def _load(page, status, reply, user: str = "testplayer") -> None:
    status.reply = reply
    before = status.count
    _submit_username(page, user)
    page.wait_for_function("() => true")
    for _ in range(50):
        if status.count > before:
            break
        page.wait_for_timeout(20)
    assert status.count > before
    page.wait_for_timeout(40)


IDLE = [
    pytest.param(_new("idle", 3), id="state"),
    pytest.param(_old(3, warming=False), id="no-state"),
    pytest.param(_old(0, warming=False, total=0), id="no-state-no-games"),
]


@pytest.mark.parametrize("reply", IDLE)
def test_polling_stops_when_nothing_is_running(page, status, reply):
    _load(page, status, reply)
    assert status.ticks(8) == 2     # three checks in all, counting the one on load
    expect(page.locator("#warmbadge")).to_be_hidden()


@pytest.mark.parametrize("reply", [
    pytest.param(_new("unavailable", total=0), id="state"),
    pytest.param(_old(0, warming=False, total=0, available=False), id="no-state"),
])
def test_polling_stops_at_once_without_an_engine(page, status, reply):
    _load(page, status, reply)
    assert status.ticks(3) == 0
    expect(page.locator("#warmbadge")).to_be_hidden()


@pytest.mark.parametrize("reply", [
    pytest.param(_new("running", 3), id="state"),
    pytest.param(_old(3, warming=True), id="no-state"),
])
def test_polling_continues_while_running_and_stops_when_ready(page, status, reply):
    _load(page, status, reply)
    assert status.ticks(10) == 10
    badge = page.locator("#warmbadge")
    expect(badge).to_contain_text("3/10")

    status.reply = {**reply, "available": True, "cached": 10, "warming": False}
    if "state" in reply:
        status.reply["state"] = "ready"
    assert status.ticks(1) == 1
    expect(badge).to_contain_text("ready for all 10")
    assert status.ticks(5) == 0


def test_running_without_a_game_count_shows_no_progress(page, status):
    """The server can forget a player's games while their run is still going."""
    _load(page, status, _new("running", 0, total=0))
    assert status.ticks(5) == 5
    expect(page.locator("#warmbadge")).to_be_hidden()


def test_polling_continues_while_queued(page, status):
    _load(page, status, _new("queued"))
    assert status.ticks(10) == 10
    expect(page.locator("#warmbadge")).to_be_hidden()
    status.reply = _new("running", 1)
    status.ticks(1)
    expect(page.locator("#warmbadge")).to_contain_text("1/10")


@pytest.mark.parametrize("idle, running", [
    pytest.param(_new("idle"), _new("running", 1), id="state"),
    pytest.param(_old(0, warming=False), _old(1, warming=True), id="no-state"),
])
def test_run_that_starts_just_after_the_report_is_noticed(page, status, idle, running):
    _load(page, status, idle)
    status.reply = running
    status.ticks(1)
    expect(page.locator("#warmbadge")).to_contain_text("1/10")
    assert status.ticks(10) == 10


def test_interrupted_run_stops_polling_and_hides_the_badge(page, status):
    _load(page, status, _new("running", 3))
    expect(page.locator("#warmbadge")).to_be_visible()
    status.reply = _new("idle", 4)
    status.ticks(6)
    expect(page.locator("#warmbadge")).to_be_hidden()
    assert status.ticks(5) == 0


def test_brief_failures_do_not_stop_polling(page, status):
    _load(page, status, _new("running", 3))
    status.reply = None
    assert status.ticks(3) == 3
    status.reply, status.http_status = {"detail": "Too many requests"}, 429
    assert status.ticks(3) == 3
    status.reply, status.http_status = _new("running", 5), 200
    status.ticks(1)
    expect(page.locator("#warmbadge")).to_contain_text("5/10")


def test_polling_gives_up_on_a_server_that_stays_down(page, status):
    _load(page, status, None)
    status.ticks(20)
    assert status.ticks(5) == 0


def test_a_new_report_starts_polling_again_for_the_new_player(page, status):
    _load(page, status, _new("idle"))
    status.ticks(6)
    _load(page, status, _new("running", 2), user="someoneelse")
    assert status.ticks(3) == 3
    assert set(status.users[-4:]) == {"someoneelse"}


def test_starting_another_report_stops_polling_for_the_old_one(page, status):
    _load(page, status, _new("running", 2))
    page.unroute("**/api/report*")
    page.route("**/api/report*", lambda route: route.fulfill(
        status=404, content_type="application/json", body='{"detail": "No such player"}'))
    page.locator("#username").fill("nobody")
    page.locator('#search button[type="submit"]').click()
    expect(page.locator("#error")).to_be_visible()
    assert status.ticks(3) == 0


def test_a_deep_report_is_not_told_to_run_deep(page, status, stub_report):
    _load(page, status, _new("running", 3))
    page.unroute("**/api/report*")
    stub_report(dict(_make_report(), engine_used=True))
    _load(page, status, _new("ready", 10))
    expect(page.locator("#metafoot")).to_contain_text("deep pass")
    expect(page.locator("#warmbadge")).to_be_hidden()
