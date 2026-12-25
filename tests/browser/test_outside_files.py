"""The fonts and Chart.js come from outside servers, and must never hold up the page."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from .test_report import WIN_RATE, _make_report, _submit_username

# Counts the charts on screen: made and not destroyed.
COUNTING_CHART_JS = """
window.drawn = [];
window.Chart = function Chart(canvas) {
  drawn.push(canvas.id);
  return { destroy() { drawn.splice(drawn.indexOf(canvas.id), 1); } };
};
Chart.defaults = { font: {}, plugins: { tooltip: {}, legend: { labels: {} } }, elements: { bar: {} } };
"""
CHARTS = ("radar", "rating", "modalCanvas")


@pytest.fixture
def slow_page(page, base_url, stub_report):
    """The page while neither outside server answers. `answer(script)` lets
    Chart.js arrive."""
    page.set_default_timeout(5000)
    waiting = []
    page.route("https://cdn.jsdelivr.net/**", lambda route: waiting.append(route))
    page.route("https://fonts.googleapis.com/**", lambda route: None)
    report = _make_report()
    report["details"] = {"win_rate": WIN_RATE}
    stub_report(report)
    page.goto(base_url, wait_until="commit")

    def answer(script):
        page.wait_for_function("document.querySelector('script[src*=jsdelivr]')")
        assert len(waiting) == 1
        waiting[0].fulfill(status=200, content_type="application/javascript", body=script)

    page.answer = answer
    return page


def _open_report_and_a_chart(page):
    _submit_username(page, "testplayer")
    expect(page.locator("#overallScore")).to_have_text("62")
    page.locator("#recordCard").click()
    expect(page.locator("#modalInterp")).to_contain_text("Even with both colours.")


def test_report_works_before_chartjs_arrives_and_then_gets_its_charts(slow_page):
    page = slow_page
    _open_report_and_a_chart(page)
    for canvas in CHARTS:
        expect(page.locator(f"#{canvas}")).to_be_hidden()
        expect(page.locator(f"#{canvas}Note")).to_have_text("Loading chart…")

    # A second report replaces the first one's charts, still waiting.
    page.locator("#modalClose").click()
    _open_report_and_a_chart(page)

    page.answer(COUNTING_CHART_JS)
    for canvas in CHARTS:
        expect(page.locator(f"#{canvas}")).to_be_visible()
        expect(page.locator(f"#{canvas}Note")).to_be_hidden()
    assert page.evaluate("Chart.defaults.elements.bar.borderRadius") == 6    # styled like the page
    assert sorted(page.evaluate("drawn")) == ["modalCanvas", "overallGauge", "radar", "rating"]

    # The charts drawn late are cleaned up like any other.
    page.locator("#modalClose").click()
    _open_report_and_a_chart(page)
    assert sorted(page.evaluate("drawn")) == ["modalCanvas", "overallGauge", "radar", "rating"]


def test_a_chart_closed_before_chartjs_arrives_is_not_drawn(slow_page):
    page = slow_page
    _open_report_and_a_chart(page)
    page.locator("#modalClose").click()
    page.locator("#tips .tip").first.click()        # a tip has no chart
    page.answer(COUNTING_CHART_JS)
    expect(page.locator("#radar")).to_be_visible()
    expect(page.locator("#modalCanvas")).to_be_hidden()
    assert "modalCanvas" not in page.evaluate("drawn")


def test_a_reply_that_is_not_chartjs_is_explained(slow_page):
    """A hotel login page, for example, can answer in its place."""
    page = slow_page
    _open_report_and_a_chart(page)
    page.answer("/* not Chart.js */")
    for canvas in CHARTS:
        expect(page.locator(f"#{canvas}")).to_be_hidden()
        expect(page.locator(f"#{canvas}Note")).to_contain_text("Chart unavailable")
