"""Browser tests for the Deep report's badge and its /api/deep-job checks.

The page's clock is faked, so minutes of polling take no real time."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from .test_report import _make_report, _submit_username

TICK_MS = 3000
RUNNING = {"job": "j1", "status": "running", "cached": 3, "total": 10}
# The next check is planned, or there won't be one: the badge shows an error or is gone.
SETTLED = "deepTimer !== null || $('deepbadge').matches('.err, .hidden')"


class Job:
    """Answers /api/deep-job with `status` and `reply`, or not at all."""

    def __init__(self, page):
        self.page, self.status, self.reply, self.count = page, 200, RUNNING, 0
        page.route("**/api/deep-job*", self._handle)

    def _handle(self, route):
        self.count += 1
        if self.status is None:
            route.abort()
        elif isinstance(self.reply, str):
            route.fulfill(status=self.status, content_type="text/html", body=self.reply)
        else:
            route.fulfill(status=self.status, json=self.reply)

    def ticks(self, n: int) -> int:
        """Let n polling intervals pass; returns how many requests they made."""
        before = self.count
        for _ in range(n):
            self.page.clock.run_for(TICK_MS)
            for _ in range(250):             # real time, for the reply to land
                if self.page.evaluate(SETTLED):
                    break
                self.page.wait_for_timeout(20)
        return self.count - before


@pytest.fixture
def job(page, stub_report):
    page.clock.install()
    page.reload()
    page.route("**/api/engine-status*", lambda r: r.fulfill(json={"state": "unavailable"}))
    report = _make_report()
    report["meta"]["deep"] = RUNNING
    stub_report(report)
    job = Job(page)
    _submit_username(page, "testplayer")
    expect(page.locator("#deepbadge")).to_contain_text("3/10")
    return job


REFUSED = [
    pytest.param(None, None, id="no-connection"),
    pytest.param(429, {"detail": "Too many requests."}, id="rate-limited"),
    pytest.param(502, "<h1>Bad gateway</h1>", id="server-error"),
]


@pytest.mark.parametrize("status, reply", REFUSED)
def test_failed_checks_are_tried_again(page, job, status, reply):
    badge = page.locator("#deepbadge")
    for _ in range(2):              # an answer in between starts the count again
        job.status, job.reply = status, reply
        assert job.ticks(19) == 19
        expect(badge).to_contain_text("3/10")
        job.status, job.reply = 200, RUNNING
        assert job.ticks(1) == 1
    job.reply = {**RUNNING, "status": "done", "result": dict(_make_report(), engine_used=True)}
    job.ticks(1)
    expect(page.locator("#metafoot")).to_contain_text("deep pass")
    expect(badge).to_be_hidden()


@pytest.mark.parametrize("status, reply", REFUSED)
def test_checks_stop_after_a_minute_of_failures(page, job, status, reply):
    job.status, job.reply = status, reply
    assert job.ticks(25) == 20
    expect(page.locator("#deepbadge")).to_contain_text("Lost touch with the Deep analysis")


@pytest.mark.parametrize("status, reply, text", [
    (404, {"detail": "That deep analysis has expired."}, "has expired"),
    (200, {**RUNNING, "status": "error", "error": "The engine stopped."}, "The engine stopped."),
])
def test_an_analysis_that_is_gone_or_failed_stops_the_checks_at_once(page, job, status, reply, text):
    job.status, job.reply = status, reply
    assert job.ticks(3) == 1
    expect(page.locator("#deepbadge")).to_contain_text(text)
    expect(page.locator("#deepbadge")).to_contain_text("Showing the quick report.")
