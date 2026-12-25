"""Stepping through a review asks the server for nothing, and still marks checks."""
from __future__ import annotations

import chess
import pytest
from playwright.sync_api import expect

from .test_report import _make_report, _submit_username

# Checks both kings: 2...Bb4+, 3...Bxd2+ and 7. Qxf7+.
GAME = "d4 e6 c4 Bb4+ Bd2 Bxd2+ Qxd2 Nc6 e4 Nge7 Qf4 O-O Qxf7+ Rxf7".split()


def _moves():
    board, moves = chess.Board(), []
    for ply, san in enumerate(GAME, 1):
        side, move = "wb"[board.turn == chess.BLACK], board.parse_san(san)
        board.push(move)
        moves.append({"ply": ply, "move_no": (ply + 1) // 2, "side": side, "san": san,
                      "uci": move.uci(), "best_uci": move.uci(), "cls": "Best", "eval": 0,
                      "is_user": side == "w", "fen": board.fen()})
    return moves


def _with_line(move, fen_before, sans):
    board = chess.Board(fen_before)
    fens, ucis = [], []
    for san in sans:
        ucis.append(board.push_san(san).uci())
        fens.append(board.fen())
    return dict(move, best_line=sans, best_line_uci=ucis, best_line_fens=fens, cls="Mistake",
                best_uci=ucis[0], best_san=sans[0], loss=100)


@pytest.fixture
def review(page, stub_report):
    page.set_default_timeout(5000)
    moves = _moves()
    # Instead of 2...Bb4+ the engine wanted something else, ending in a check too.
    moves[3] = _with_line(moves[3], moves[2]["fen"], ["d5", "cxd5", "Bb4+"])
    page.route("**/api/review*", lambda r: r.fulfill(json={
        "white": {"username": "testplayer"}, "black": {"username": "rival"},
        "opening_name": "Test", "depth": 10, "acpl": 20, "summary": {"Best": 1},
        "moves": moves, "initial_eval": 0,
        "key_moments": [{"kind": "bad", "ply": 5, "move_no": 3, "side": "w", "san": "Bd2",
                         "title": "Turning point", "cls": "Mistake", "best_san": "Nc3",
                         "best_uci": "b1c3", "fen_before": moves[3]["fen"]}]}))
    stub_report(_make_report())
    _submit_username(page, "testplayer")
    # The review opens on its key moment, a board to play on, which asks once.
    with page.expect_request("**/api/board/legal*"):
        page.locator("#gameslist button").first.click()
    expect(page.locator("#movelist .mv")).to_have_count(len(GAME))
    page.asked = []
    page.on("request", lambda r: "/api/board/legal" in r.url and page.asked.append(r.url))
    return page


def _checked(page):
    return page.evaluate("[...document.querySelectorAll('#board .chk')].map((s) => s.dataset.sq)")


def test_stepping_through_a_review_marks_checks_without_asking(review):
    page, board, want, got = review, chess.Board(), [], []
    page.locator("#navFirst").click()
    for san in GAME:
        board.push_san(san)
        want.append([chess.square_name(board.king(board.turn))] if board.is_check() else [])
        page.locator("#navNext").click()
        got.append(_checked(page))
    assert got == want and want.count([]) == len(GAME) - 3
    page.wait_for_timeout(100)
    assert page.asked == []


def test_flip_and_engine_line_mark_checks_too(review):
    page = review
    page.locator('#movelist .mv[data-ply="4"]').click()
    assert _checked(page) == ["e1"]
    page.locator("#review .bt-flip").click()
    assert _checked(page) == ["e1"]
    page.locator("#lineBtn").click()
    assert _checked(page) == []         # the line's move, not the game's
    page.locator("#engineLine .lnmv").nth(2).click()
    assert _checked(page) == ["e1"]
    assert page.asked == []


def test_retrying_a_mistake_still_asks_for_the_legal_moves(review):
    page = review
    page.locator("#navFirst").click()
    page.locator("#keymoments .km").first.click()
    expect(page.locator("#board .chk")).to_have_attribute("data-sq", "e1")
    page.locator('#board .sq[data-sq="b1"]').click()
    expect(page.locator('#board .sq[data-sq="c3"].tgt')).to_be_visible()     # a dot


def test_a_refused_answer_is_asked_for_again(page, stub_report):
    page.set_default_timeout(5000)
    replies = [429, 200]
    page.route("**/api/board/legal*", lambda r: r.fulfill(
        status=replies.pop(0), json={"moves": ["e2e4"], "check": None}))
    fen = chess.STARTING_FEN
    assert page.evaluate("legalFor", fen) is None
    assert page.evaluate("legalFor", fen) == {"moves": ["e2e4"], "check": None}
    assert page.evaluate("legalFor", fen) and replies == []     # a good answer is kept
