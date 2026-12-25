"""A report that stopped at the download limit says how far back it looked."""
from __future__ import annotations

from playwright.sync_api import expect

from .test_report import _make_report


def _analyze(page, name):
    page.locator("#username").fill(name)
    page.locator("#search button[type=submit]").click()
    expect(page.locator("#pname")).to_contain_text(name)


def test_note_shows_only_for_a_shortened_report(page):
    page.set_default_timeout(5000)
    short, full = _make_report(display_name="Short"), _make_report(display_name="Full")
    short["meta"]["searched_back_to"] = "2024-03"
    page.route("**/api/report*", lambda r: r.fulfill(
        json=short if "username=Short" in r.request.url else full))
    note = page.locator("#searchnote")
    _analyze(page, "Short")
    expect(note).to_be_visible()
    expect(note).to_contain_text("stopped at 2024-03")
    _analyze(page, "Full")
    expect(note).to_be_hidden()
