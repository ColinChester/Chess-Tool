"""Opening a second game while the first one's review is still loading must show
the second game, whatever order the replies arrive in."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from .test_report import _make_report, _submit_username

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
OPENING = {"game-1": "Italian Game", "game-2": "Sicilian Defense"}


def _review(uuid):
    move = {"ply": 1, "move_no": 1, "side": "w", "san": "e4", "uci": "e2e4", "best_uci": "e2e4",
            "cls": "Best", "eval": 20, "is_user": True, "fen": START}
    return {"white": {"username": "testplayer"}, "black": {"username": f"rival of {uuid}"},
            "opening_name": OPENING[uuid], "depth": 10, "acpl": 20, "summary": {"Best": 1},
            "moves": [move], "key_moments": [], "initial_eval": 0}


# Counts the replies the page has finished acting on. It reads each with
# json(), and the timer runs only after the code waiting for that.
COUNT_REPLIES = """() => {
  window.repliesHandled = 0;
  const read = Response.prototype.json;
  Response.prototype.json = function () {
    const reply = read.call(this);
    reply.finally(() => setTimeout(() => { window.repliesHandled++; }));
    return reply;
  };
}"""


class Reviews:
    """Holds each /api/review request until the test answers it."""

    def __init__(self, page):
        self.page, self.held = page, {}
        page.evaluate(COUNT_REPLIES)
        page.route("**/api/review*", lambda r: self.held.__setitem__(
            r.request.url.split("uuid=")[1].split("&")[0], r))

    def open(self, uuid):
        self.page.locator(f'#gameslist button[data-uuid="{uuid}"]').click()
        for _ in range(250):
            if uuid in self.held:
                return
            self.page.wait_for_timeout(20)
        raise AssertionError(f"no review was requested for {uuid}")

    def answer(self, uuid, status=200):
        before = self.page.evaluate("repliesHandled")
        self.held.pop(uuid).fulfill(
            status=status, json=_review(uuid) if status == 200 else {"detail": "too slow"})
        self.page.wait_for_function("n => repliesHandled > n", arg=before)


@pytest.fixture
def reviews(page, stub_report):
    page.set_default_timeout(5000)
    stub_report(_make_report())
    _submit_username(page, "testplayer")
    return Reviews(page)


def _open_both(page, reviews):
    reviews.open("game-1")
    page.locator("#reviewClose").click()
    reviews.open("game-2")


@pytest.mark.parametrize("status", [200, 503])
def test_late_reply_does_not_replace_the_open_review(page, reviews, status):
    _open_both(page, reviews)
    reviews.answer("game-2")
    expect(page.locator("#reviewtitle")).to_contain_text("Sicilian Defense")
    reviews.answer("game-1", status)
    expect(page.locator("#reviewtitle")).to_contain_text("Sicilian Defense")
    expect(page.locator("#movelist .mv")).to_have_count(1)
    assert page.evaluate("REVIEW.opening_name") == "Sicilian Defense"


@pytest.mark.parametrize("status", [200, 503])
def test_earlier_reply_does_not_end_the_wait_for_the_open_review(page, reviews, status):
    _open_both(page, reviews)
    reviews.answer("game-1", status)
    expect(page.locator("#reviewtitle")).to_have_text("Analyzing game with Stockfish…")
    expect(page.locator("#movelist .spinner")).to_be_visible()
    reviews.answer("game-2")
    expect(page.locator("#reviewtitle")).to_contain_text("Sicilian Defense")


def test_closed_review_stays_closed_when_its_reply_arrives(page, reviews):
    reviews.open("game-1")
    page.keyboard.press("Escape")
    reviews.answer("game-1")
    expect(page.locator("#review")).to_be_hidden()
    assert page.evaluate("REVIEW") is None


def test_slow_notice_of_a_closed_review_is_not_shown_in_the_next(page, stub_report):
    page.set_default_timeout(5000)
    page.clock.install(time=1_700_000_000)
    page.reload()
    stub_report(_make_report())
    _submit_username(page, "testplayer")
    page.clock.pause_at(1_700_000_600)      # from here only run_for moves the clock
    reviews = Reviews(page)
    reviews.open("game-1")
    page.locator("#reviewClose").click()
    page.clock.run_for(15_000)
    reviews.open("game-2")
    page.clock.run_for(8_000)       # 23 seconds for the first game, 8 for this one
    expect(page.locator("#movelist .loadmsg")).to_have_text("Reviewing every move…")
    page.clock.run_for(13_000)
    expect(page.locator("#movelist .loadmsg")).to_contain_text("Still reviewing")
