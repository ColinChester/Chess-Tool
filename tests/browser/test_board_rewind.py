"""Browser tests for looking back at earlier positions on the Board tab."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from .test_board import MOVES, _play_move, _sq

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
FOOLS_MATE = [("f2", "f3"), ("e7", "e5"), ("g2", "g4"), ("d8", "h4")]
LINE = ["1. e4", "1… e5", "2. Nf3", "2… Nc6"]


def _start(page, moves=MOVES):
    page.set_default_timeout(5000)      # a missing control should fail quickly
    page.locator("#tabBoard").click()
    page.locator("#sPlayBtn").click()
    expect(page.locator("#sPlayCtl")).to_be_visible()
    for frm, to in moves:
        _play_move(page, frm, to)


def _chip(page, i: int):
    return page.locator("#sHistory .hmv").nth(i)


def _expect_line(page, labels: list[str]) -> None:
    expect(page.locator("#sHistory .hmv")).to_have_text(labels)


def _expect_fen(page, fen: str) -> None:
    """The FEN under the board, and the pieces actually drawn, match `fen`."""
    expect(page.locator("#sFenOut")).to_have_text(fen)
    drawn = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll("#sboard .sq")]
        .filter((s) => s.querySelector(".pc"))
        .map((s) => [s.dataset.sq, s.querySelector(".pc").classList[1]]))""")
    want = {}
    for r, row in enumerate(fen.split(" ")[0].split("/")):
        file = 0
        for ch in row:
            if ch.isdigit():
                file += int(ch)
            else:
                want["abcdefgh"[file] + str(8 - r)] = ("w" if ch.isupper() else "b") + ch.upper()
                file += 1
    assert drawn == want


def _arrow(page) -> list[str] | None:
    """The squares the one arrow on the board points from and to, read from where
    it is drawn on screen."""
    assert page.locator("#sboard svg.arrows line").count() <= 1
    return page.evaluate("""() => {
      const line = document.querySelector("#sboard svg.arrows line");
      if (!line) return null;
      const box = document.querySelector("#sboard").getBoundingClientRect();
      const at = (x, y) => [...document.querySelectorAll("#sboard .sq")].find((s) => {
        const r = s.getBoundingClientRect();
        const px = box.x + x * box.width / 8, py = box.y + y * box.height / 8;
        return px >= r.left && px < r.right && py >= r.top && py < r.bottom;
      }).dataset.sq;
      const tip = document.querySelector("#sboard svg.arrows polygon")
        .getAttribute("points").split(" ")[0].split(",").map(Number);
      return [at(+line.getAttribute("x1"), +line.getAttribute("y1")), at(...tip)];
    }""")


def _expect_live(page) -> None:
    expect(page.locator("#sBrowse")).to_be_hidden()
    expect(page.locator("#sboard.browsing")).to_have_count(0)


class Held:
    """Holds /api/board/<name> requests so a test can answer them when it likes."""

    def __init__(self, page, name: str = "move"):
        self.page, self.routes, self.url = page, [], f"**/api/board/{name}*"
        page.route(self.url, lambda route: self.routes.append(route))

    def wait(self, n: int = 1):
        for _ in range(100):
            if len(self.routes) >= n:
                return
            self.page.wait_for_timeout(20)
        raise AssertionError(f"expected {n} request(s), saw {len(self.routes)}")

    def release(self, i: int = 0) -> None:
        with self.page.expect_response(self.url):
            self.routes[i].continue_()
        self.page.wait_for_timeout(50)


# ---- looking back ----

def test_clicking_an_earlier_move_shows_its_position(page):
    _start(page)
    _chip(page, 0).click()
    _expect_fen(page, AFTER_E4)
    assert _arrow(page) == ["e2", "e4"]
    expect(page.locator("#sTurn")).to_contain_text("Black to move")

    _chip(page, 1).click()
    _expect_fen(page, AFTER_E5)
    assert _arrow(page) == ["e7", "e5"]
    expect(page.locator("#sTurn")).to_contain_text("White to move")
    expect(page.locator("#sFeedback")).to_contain_text("e5 played.")
    _expect_line(page, LINE)


def test_earlier_position_is_marked_and_warns_before_moves_are_lost(page):
    _start(page)
    _expect_live(page)
    _chip(page, 1).click()
    bar = page.locator("#sBrowse")
    expect(bar).to_be_visible()
    expect(bar).to_contain_text("Earlier position")
    expect(bar).to_contain_text("1… e5")
    expect(bar).to_contain_text("replaces the 2 moves after it")
    expect(page.locator("#sboard.browsing")).to_have_count(1)
    expect(page.locator("#sHistory .hmv.later")).to_have_text(LINE[2:])

    _chip(page, 2).click()
    expect(bar).to_contain_text("replaces the move after it")


@pytest.mark.parametrize("how", ["button", "last move"])
def test_returning_to_the_current_position(page, how):
    _start(page)
    live = page.locator("#sFenOut").inner_text()
    _chip(page, 0).click()
    (page.locator("#sLive") if how == "button" else _chip(page, 3)).click()
    _expect_live(page)
    _expect_fen(page, live)
    assert _arrow(page) is None
    expect(_chip(page, 3)).to_have_class("hmv on")
    expect(page.locator("#sFeedback")).to_contain_text("Nc6 played.")
    _play_move(page, "f1", "c4")
    _expect_line(page, [*LINE, "3. Bc4"])


def test_copying_the_fen_copies_the_position_on_screen(page):
    page.evaluate("""() => Object.defineProperty(navigator, "clipboard",
        { value: { writeText: (t) => { window.__copied = t; } } })""")
    _start(page)
    _chip(page, 0).click()
    page.locator("#sFenOut").click()
    assert page.evaluate("window.__copied") == AFTER_E4


def test_flip_keeps_the_earlier_position_and_its_arrow(page):
    _start(page)
    _chip(page, 0).click()
    page.locator('.boardtools[data-board="sboard"] .bt-flip').click()
    expect(page.locator("#sboard .sq").first).to_have_attribute("data-sq", "h1")
    _expect_fen(page, AFTER_E4)
    assert _arrow(page) == ["e2", "e4"]
    expect(page.locator("#sBrowse")).to_be_visible()


def test_looking_back_drops_a_half_made_move(page):
    _start(page)
    _sq(page, "f1").click()
    _chip(page, 1).click()
    expect(page.locator("#sboard .psel")).to_have_count(0)
    _sq(page, "c4").click()     # must not finish the bishop move
    _expect_line(page, LINE)
    _expect_fen(page, AFTER_E5)


# ---- playing from an earlier position ----

def test_move_from_an_earlier_position_replaces_the_later_moves(page):
    _start(page)
    _chip(page, 1).click()
    with page.expect_request("**/api/board/move*") as req:
        _sq(page, "d2").click()
        _sq(page, "d4").click()
    assert parse_qs(urlparse(req.value.url).query) == {"fen": [AFTER_E5], "move": ["d2d4"]}
    _expect_line(page, ["1. e4", "1… e5", "2. d4"])
    _expect_live(page)
    _expect_fen(page, "rnbqkbnr/pppp1ppp/8/4p3/3PP3/8/PPP2PPP/RNBQKBNR b KQkq - 0 2")

    # Undo steps back along the new line only.
    page.locator("#sUndo").click()
    _expect_line(page, ["1. e4", "1… e5"])
    _expect_fen(page, AFTER_E5)


def test_dragging_a_piece_in_an_earlier_position_plays_from_there(page):
    _start(page)
    _chip(page, 0).click()
    _sq(page, "c7").locator(".pc").drag_to(_sq(page, "c5"))
    _expect_line(page, ["1. e4", "1… c5"])
    _expect_fen(page, "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")


@pytest.mark.parametrize("failure", ["refused", "network"])
def test_failed_move_from_an_earlier_position_loses_nothing(page, failure):
    _start(page)
    _chip(page, 1).click()
    page.route("**/api/board/move*", lambda route: route.abort() if failure == "network"
               else route.fulfill(status=429, content_type="application/json",
                                  body=json.dumps({"detail": "Too many requests."})))
    _sq(page, "d2").click()
    _sq(page, "d4").click()
    expect(page.locator("#sFeedback .warnnote")).to_be_visible()
    _expect_line(page, LINE)
    _expect_fen(page, AFTER_E5)
    expect(page.locator("#sBrowse")).to_be_visible()

    page.unroute("**/api/board/move*")
    _chip(page, 3).click()
    _play_move(page, "f1", "c4")


# ---- Undo ----

def test_undo_is_off_while_looking_back(page):
    """It would remove the newest move, which isn't the one on screen."""
    _start(page)
    _chip(page, 1).click()
    expect(page.locator("#sUndo")).to_be_disabled()
    page.locator("#sLive").click()
    page.locator("#sUndo").click()
    _expect_line(page, LINE[:3])


# ---- slow grading ----

def test_history_is_locked_while_a_move_is_graded(page):
    _start(page)
    held = Held(page)
    _chip(page, 1).click()
    _sq(page, "d2").click()
    _sq(page, "d4").click()
    held.wait()
    for i in range(4):
        expect(_chip(page, i)).to_be_disabled()
    expect(page.locator("#sLive")).to_be_disabled()
    _expect_line(page, LINE)            # nothing is lost until the move is accepted
    held.release()
    _expect_line(page, ["1. e4", "1… e5", "2. d4"])
    expect(_chip(page, 0)).to_be_enabled()


def test_undo_cancels_a_move_still_being_graded(page):
    _start(page)
    held = Held(page)
    _chip(page, 1).click()
    _sq(page, "d2").click()
    _sq(page, "d4").click()
    held.wait()
    page.locator("#sUndo").click()
    expect(page.locator("#sFeedback")).to_contain_text("cancelled")
    held.release()
    _expect_line(page, LINE)
    _expect_fen(page, AFTER_E5)
    expect(page.locator("#sBrowse")).to_be_visible()


def test_reply_to_a_cancelled_move_does_not_unlock_the_next_one(page):
    _start(page, [])
    held = Held(page)
    _sq(page, "e2").click()
    _sq(page, "e4").click()
    held.wait(1)
    page.locator("#sUndo").click()
    _sq(page, "d2").click()
    _sq(page, "d4").click()
    held.wait(2)
    held.release(0)
    _sq(page, "c2").click()             # still busy with d4: must be ignored
    expect(page.locator("#sboard .sq.psel")).to_have_attribute("data-sq", "d2")
    held.release(1)
    _expect_line(page, ["1. d4"])


def test_editing_the_board_cancels_a_move_still_being_graded(page):
    _start(page)
    held = Held(page)
    _sq(page, "f1").click()
    _sq(page, "c4").click()
    held.wait()
    page.locator("#sEdit").click()
    held.release()
    expect(page.locator("#sModeLabel")).to_have_text("Setup")
    expect(_sq(page, "f1").locator(".pc")).to_be_visible()
    _expect_line(page, LINE)


# ---- setup mode ----

def test_editing_uses_the_position_on_screen(page):
    _start(page)
    _chip(page, 0).click()
    page.locator("#sEdit").click()
    _expect_live(page)
    expect(page.locator("#sSideSel")).to_have_value("b")
    expect(_sq(page, "e5").locator(".pc")).to_have_count(0)
    expect(page.locator("#sFeedback")).to_contain_text("clears the moves")

    page.locator("#sPlayBtn").click()
    expect(page.locator("#sPlayCtl")).to_be_visible()
    _expect_fen(page, AFTER_E4)
    expect(page.locator("#sHistory .hmv")).to_have_count(0)


def test_clicking_a_move_in_setup_returns_to_the_game(page):
    _start(page)
    live = page.locator("#sFenOut").inner_text()
    page.locator("#sEdit").click()
    page.locator("#sClear").click()
    _chip(page, 1).click()
    expect(page.locator("#sPlayCtl")).to_be_visible()
    _expect_fen(page, AFTER_E5)
    page.locator("#sLive").click()
    _expect_fen(page, live)


def _press_play_and_hold_the_reply(page) -> Held:
    page.locator("#sEdit").click()
    held = Held(page, "validate")
    page.locator("#sPlayBtn").click()
    held.wait()
    return held


def test_late_play_reply_does_not_discard_newer_edits(page):
    _start(page)
    held = _press_play_and_hold_the_reply(page)
    _sq(page, "a2").click()                 # take the pawn off
    held.release()
    expect(page.locator("#sModeLabel")).to_have_text("Setup")
    expect(_sq(page, "a2").locator(".pc")).to_have_count(0)
    expect(page.locator("#sFeedback")).to_contain_text("again")
    _expect_line(page, LINE)

    page.unroute("**/api/board/validate*")
    page.locator("#sPlayBtn").click()
    expect(page.locator("#sPlayCtl")).to_be_visible()
    expect(_sq(page, "a2").locator(".pc")).to_have_count(0)


def test_drag_begun_in_setup_does_not_become_a_move(page):
    _start(page, [])
    held = _press_play_and_hold_the_reply(page)
    _sq(page, "e2").hover()
    page.mouse.down()
    _sq(page, "e3").hover()
    held.release()
    expect(page.locator("#sPlayCtl")).to_be_visible()
    _sq(page, "e4").hover()
    page.mouse.up()
    page.wait_for_timeout(200)
    expect(page.locator("#sHistory .hmv")).to_have_count(0)
    expect(page.locator(".pc.ghost")).to_have_count(0)
    _play_move(page, "e2", "e4")            # the board still works


def test_late_play_reply_does_not_clear_a_game_gone_back_to(page):
    _start(page)
    held = _press_play_and_hold_the_reply(page)
    _chip(page, 1).click()
    held.release()
    _expect_line(page, LINE)
    _expect_fen(page, AFTER_E5)


# ---- game over and check ----

def test_game_over_shows_again_after_looking_back(page):
    _start(page, FOOLS_MATE)
    status = page.locator("#sStatus")
    expect(status).to_contain_text("Checkmate")
    text = status.inner_text()
    _chip(page, 1).click()
    expect(status).to_have_text("")
    page.locator("#sLive").click()
    expect(status).to_have_text(text)
    expect(page.locator("#sFeedback")).to_contain_text("Checkmate")


def test_finished_game_ignores_moves_and_keeps_its_result(page):
    _start(page, FOOLS_MATE)
    held = Held(page)
    _sq(page, "e2").click()
    _sq(page, "e4").click()
    _sq(page, "d2").locator(".pc").drag_to(_sq(page, "d4"))
    page.wait_for_timeout(200)
    assert held.routes == []
    expect(page.locator("#sFeedback")).to_contain_text("Checkmate")


def test_play_on_from_before_the_game_ended(page):
    _start(page, FOOLS_MATE)
    _chip(page, 1).click()
    _sq(page, "e2").click()
    _sq(page, "e4").click()
    _expect_line(page, ["1. f3", "1… e5", "2. e4"])
    expect(page.locator("#sStatus")).to_have_text("")
    _play_move(page, "g8", "f6")


def test_dropped_move_leaves_no_hints_while_it_is_graded(page):
    _start(page)
    held = Held(page)
    _sq(page, "f1").click()
    expect(page.locator("#sboard .sq.tgt").first).to_be_visible()
    _sq(page, "f1").locator(".pc").drag_to(_sq(page, "c4"))
    held.wait()
    expect(page.locator("#sboard .sq.tgt, #sboard .sq.psel")).to_have_count(0)
    held.release()
    _expect_line(page, [*LINE, "3. Bc4"])


# ---- graded moves ----

def test_arrow_colour_follows_the_grade(page):
    grades = iter(["Best", "Blunder", "Good", "Mistake"])

    def grade(route):
        res = route.fetch()
        body = res.json()
        body.update(graded=True, cls=next(grades), played_san=body["san"], eval_after=20,
                    comment="", best_line=[])
        route.fulfill(response=res, body=json.dumps(body))

    page.route("**/api/board/move*", grade)
    _start(page, MOVES[:3])
    line = page.locator("#sboard svg.arrows line")
    expect(line).to_have_count(0)           # a good latest move needs no arrow
    _play_move(page, "b8", "c6")
    assert _arrow(page) == ["b8", "c6"]     # a weak one gets it
    _chip(page, 0).click()
    good = line.get_attribute("stroke")
    _chip(page, 1).click()
    assert line.get_attribute("stroke") not in (None, good)
    expect(page.locator("#sFeedback")).to_contain_text("Blunder")


# ---- keyboard and narrow screens ----

def test_moves_and_return_button_work_from_the_keyboard(page):
    _start(page)
    _chip(page, 1).focus()
    page.keyboard.press("Enter")
    _expect_fen(page, AFTER_E5)
    expect(_chip(page, 1)).to_be_focused()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Space")
    _expect_fen(page, AFTER_E4)
    expect(_chip(page, 0)).to_be_focused()

    page.locator("#sLive").focus()
    page.keyboard.press("Enter")
    _expect_live(page)
    expect(_chip(page, 3)).to_be_focused()


@pytest.mark.parametrize("width", [320, 390, 768])
def test_earlier_position_fits_narrow_screens(page, width):
    page.set_viewport_size({"width": width, "height": 800})
    _start(page)
    _chip(page, 1).click()
    board = page.locator("#sboard").bounding_box()
    for sel in ("#sBrowse", "#sLive"):
        box = page.locator(sel).bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width
    bar = page.locator("#sBrowse").bounding_box()
    assert 0 <= bar["y"] - (board["y"] + board["height"]) < 40   # right under the board
