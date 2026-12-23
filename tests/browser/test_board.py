"""Browser tests for the Board tab (analysis sandbox) on main."""
from __future__ import annotations

import requests
from playwright.sync_api import expect

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
MOVES = [("e2", "e4"), ("e7", "e5"), ("g1", "f3"), ("b8", "c6")]


def _sq(page, name: str):
    return page.locator(f'#sboard .sq[data-sq="{name}"]')


def _play_move(page, frm: str, to: str) -> None:
    before = page.locator("#sHistory .hmv").count()
    _sq(page, frm).click()
    _sq(page, to).click()
    expect(page.locator("#sHistory .hmv")).to_have_count(before + 1)


def test_server_runs_without_stockfish(base_url):
    r = requests.get(f"{base_url}/api/board/validate", params={"fen": START_FEN}, timeout=5)
    r.raise_for_status()
    body = r.json()
    assert body["valid"] is True
    assert body["engine_available"] is False


def test_board_play_history_flip_and_undo(page):
    page.locator("#tabBoard").click()
    expect(page.locator("#sandbox")).to_be_visible()

    page.locator("#sPlayBtn").click()
    expect(page.locator("#sPlayCtl")).to_be_visible()
    expect(page.locator("#sModeLabel")).to_have_text("Play")
    expect(page.locator("#sTurn")).to_contain_text("White to move")

    for frm, to in MOVES:
        _play_move(page, frm, to)

    # Pieces reflect the played opening line.
    expect(_sq(page, "e4").locator(".pc")).to_be_visible()
    expect(_sq(page, "e2").locator(".pc")).to_have_count(0)
    expect(_sq(page, "e5").locator(".pc")).to_be_visible()
    expect(_sq(page, "f3").locator(".pc")).to_be_visible()
    expect(_sq(page, "c6").locator(".pc")).to_be_visible()
    expect(_sq(page, "b8").locator(".pc")).to_have_count(0)
    expect(page.locator("#sHistory .hmv")).to_have_count(4)
    expect(page.locator("#sFeedback")).to_contain_text("Nc6 played.")

    # Clicking an earlier move shows the position after it, with its feedback;
    # clicking the last move returns to the current position.
    move2 = page.locator("#sHistory .hmv").nth(1)
    expect(move2).to_contain_text("e5")
    move2.click()
    expect(move2).to_have_class("hmv on")
    expect(page.locator("#sFeedback")).to_contain_text("e5 played.")
    expect(_sq(page, "f3").locator(".pc")).to_have_count(0)
    expect(_sq(page, "b8").locator(".pc")).to_be_visible()

    move4 = page.locator("#sHistory .hmv").nth(3)
    move4.click()
    expect(move4).to_have_class("hmv on")
    expect(page.locator("#sFeedback")).to_contain_text("Nc6 played.")
    expect(_sq(page, "c6").locator(".pc")).to_be_visible()

    # Flip the board and verify square coordinates invert, then flip back.
    flip_btn = page.locator('.boardtools[data-board="sboard"] .bt-flip')
    expect(page.locator("#sboard .sq").first).to_have_attribute("data-sq", "a8")
    a8_before = _sq(page, "a8").bounding_box()
    h1_before = _sq(page, "h1").bounding_box()
    assert a8_before["x"] < h1_before["x"] and a8_before["y"] < h1_before["y"]

    flip_btn.click()
    expect(page.locator("#sboard .sq").first).to_have_attribute("data-sq", "h1")
    a8_after = _sq(page, "a8").bounding_box()
    h1_after = _sq(page, "h1").bounding_box()
    assert h1_after["x"] < a8_after["x"] and h1_after["y"] < a8_after["y"]

    flip_btn.click()
    expect(page.locator("#sboard .sq").first).to_have_attribute("data-sq", "a8")

    # Undo rolls back the last move and lets play resume.
    page.locator("#sUndo").click()
    expect(page.locator("#sHistory .hmv")).to_have_count(3)
    expect(_sq(page, "c6").locator(".pc")).to_have_count(0)
    expect(_sq(page, "b8").locator(".pc")).to_be_visible()
    expect(page.locator("#sTurn")).to_contain_text("Black to move")

    _play_move(page, "b8", "c6")
    expect(_sq(page, "c6").locator(".pc")).to_be_visible()
    expect(page.locator("#sHistory .hmv")).to_have_count(4)
