"""The background-analysis badge polls /api/engine-status only while an answer
can still change. Uses a fake clock and fake responses, so nothing sleeps."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from .test_report import _make_report, _submit_username

# Answers each status request from `replies` (the last one repeats) and counts
# requests in `polls`. A reply of null waits for the test to call `release`.
FAKE_STATUS_JS = """(replies) => {
  const realFetch = window.fetch;
  window.polls = 0;
  window.fetch = (url, ...rest) => {
    if (!String(url).startsWith("/api/engine-status")) return realFetch(url, ...rest);
    const reply = replies[Math.min(window.polls++, replies.length - 1)];
    const response = (body) => new Response(JSON.stringify(body));
    if (reply) return Promise.resolve(response(reply));
    return new Promise((resolve) => { window.release = (body) => resolve(response(body)); });
  };
}"""


def _status(state: str, cached: int = 0) -> dict:
    return {"available": state in ("running", "ready"), "state": state,
            "warming": state == "running", "total": 2, "cached": cached}


@pytest.fixture
def analyze(page, stub_report):
    """Analyze a player with the given status replies, on a stopped clock."""
    def _analyze(*replies):
        page.clock.install(time=1700003000)
        page.clock.pause_at(1700003001)     # install alone keeps real time
        page.evaluate(FAKE_STATUS_JS, list(replies))
        stub_report(_make_report())
        _submit_username(page, "testplayer")
        page.wait_for_function("window.polls === 1", polling=50)
    return _analyze


def _polls_after_a_minute(page) -> int:
    for _ in range(15):
        page.clock.run_for(4000)
    return page.evaluate("window.polls")


@pytest.mark.parametrize("state", ["idle", "unavailable"])
def test_polling_stops_when_no_run_is_coming(page, analyze, state):
    analyze(_status(state))
    assert _polls_after_a_minute(page) == 1
    expect(page.locator("#warmbadge")).to_be_hidden()


def test_polling_stops_and_badge_hides_when_a_run_is_interrupted(page, analyze):
    analyze(_status("running", cached=1), _status("idle", cached=1))
    expect(page.locator("#warmbadge")).to_contain_text("1/2")
    assert _polls_after_a_minute(page) == 2
    expect(page.locator("#warmbadge")).to_be_hidden()


def test_polling_follows_a_queued_run_until_it_is_ready(page, analyze):
    analyze(_status("queued"), _status("running", cached=1), _status("ready", cached=2))
    expect(page.locator("#warmbadge")).to_be_hidden()
    page.clock.run_for(4000)
    expect(page.locator("#warmbadge")).to_contain_text("1/2")
    assert _polls_after_a_minute(page) == 3
    expect(page.locator("#warmbadge")).to_contain_text("ready for all 2")


def test_polling_continues_after_an_error_response(page, analyze):
    analyze({"detail": "Too many requests."}, _status("ready", cached=2))
    assert _polls_after_a_minute(page) == 2


def test_late_answer_for_an_earlier_report_is_ignored(page, analyze):
    """A slow answer for the previous player must not stop the polling, or
    set the badge, for the one now on screen."""
    analyze(None, _status("running", cached=1))
    page.locator('#search button[type="submit"]').click()
    page.wait_for_function("window.polls === 2", polling=50)
    expect(page.locator("#warmbadge")).to_contain_text("1/2")
    page.evaluate("(body) => window.release(body)", _status("idle"))
    expect(page.locator("#warmbadge")).to_be_visible()
    page.clock.run_for(4000)
    assert page.evaluate("window.polls") == 3
