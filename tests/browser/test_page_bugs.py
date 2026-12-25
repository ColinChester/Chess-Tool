"""Browser tests reproducing and verifying fixes for page bugs."""
from __future__ import annotations

import json

from playwright.sync_api import expect

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"


def _minimal_report() -> dict:
    return {
        "overall_skill": 60,
        "engine_used": False,
        "focus_habit": None,
        "player": {
            "username": "testplayer",
            "name": "Test Player",
            "avatar": None,
            "url": "https://www.chess.com/member/testplayer",
            "country": "US",
            "title": None,
            "ratings": {"blitz": {"rating": 1500, "best": 1550, "record": {"w": 1, "l": 1, "d": 0}}},
        },
        "overall": {"wins": 1, "draws": 0, "losses": 1, "score_pct": 50.0, "rating_series": []},
        "skills": [
            {
                "key": "time_management",
                "label": "Time Management",
                "score": 60,
                "confidence": "high",
                "stats": {"games_analyzed": 2, "lost_on_time_pct": 0, "time_scramble_games_pct": 0},
            },
            {
                "key": "openings",
                "label": "Openings",
                "score": 60,
                "confidence": "estimate",
                "stats": {"distinct_openings": 1, "top_families": []},
            },
        ],
        "tips": [],
        "games": [
            {
                "uuid": "g1",
                "url": "https://www.chess.com/game/live/1",
                "end_time": 1700000000,
                "time_class": "blitz",
                "opening_name": "King's Pawn",
                "color": "white",
                "result": "win",
                "user_rating": 1500,
                "opp_rating": 1500,
                "plies": 2,
            }
        ],
        "details": {
            "time_management": {
                "label": "Time Management",
                "phases": {"opening": 5, "middlegame": 7, "endgame": 4},
                "interpretation": [{"status": "good", "title": "Steady", "text": "Even pacing."}],
                "how_to_improve": ["Keep checking the clock."],
            }
        },
        "meta": {
            "games_analyzed": 2,
            "engine_games": 0,
            "requested_limit": 60,
            "time_class_filter": None,
            "engine_available": False,
            "generated_at": 1700000000,
        },
    }


def _install_deferred_grade(page) -> None:
    """Wrap window.fetch so /api/practice/grade waits until released by the test."""
    page.evaluate("""() => {
      window.__gradeReqs = [];
      const orig = window.fetch.bind(window);
      window.fetch = (url, opts) => {
        if (String(url).includes('/api/practice/grade')) {
          return new Promise((resolve) => {
            window.__gradeReqs.push({
              url: String(url),
              resolve: (status, body) => resolve({
                ok: status >= 200 && status < 300,
                status,
                json: async () => body,
              }),
            });
          });
        }
        return orig(url, opts);
      };
    }""")


def test_drill_click_during_grading_scores_once(page):
    page.set_default_timeout(5000)
    page.route(
        "**/api/practice",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "engine_available": True,
                "guide": [],
                "drills": [{
                    "fen": START_FEN,
                    "side": "white",
                    "theme": "Opening",
                    "prompt": "Play a central pawn move.",
                    "hint": "Try e4.",
                    "principle": "Control the center.",
                }],
            }),
        ),
    )
    _install_deferred_grade(page)
    page.locator("#tabPractice").click()
    expect(page.locator('#pboard .sq[data-sq="e2"]')).to_be_visible()

    # First move submission starts grading.
    page.locator('#pboard .sq[data-sq="e2"]').click()
    page.locator('#pboard .sq[data-sq="e4"]').click()
    expect(page.locator("#drillFeedback")).to_contain_text("Grading…")
    assert page.evaluate("() => window.__gradeReqs.length") == 1

    # Clicking the target square again (or re-playing the move) while grading must be ignored.
    page.locator('#pboard .sq[data-sq="e4"]').click()
    page.locator('#pboard .sq[data-sq="e2"]').click()
    page.locator('#pboard .sq[data-sq="e4"]').click()
    assert page.evaluate("() => window.__gradeReqs.length") == 1

    page.evaluate("""() => {
      for (const req of window.__gradeReqs) {
        req.resolve(200, {
          cls: 'Best', played_san: 'e4', played_uci: 'e2e4',
          best_san: 'e4', best_uci: 'e2e4', eval_after: 30, comment: 'Strong start.',
        });
      }
    }""")
    expect(page.locator("#drillScore")).to_have_text("Score 1/1")


def test_leaving_retry_before_grade_arrives_does_not_draw_or_throw(page, stub_report):
    page.set_default_timeout(5000)
    stub_report(_minimal_report())
    page.route(
        "**/api/review*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "white": {"username": "testplayer"},
                "black": {"username": "opp"},
                "opening_name": "King's Pawn",
                "depth": 12,
                "acpl": 20,
                "beginner": False,
                "summary": {"Good": 2},
                "initial_eval": 0,
                "moves": [
                    {
                        "ply": 1, "move_no": 1, "side": "w", "san": "e4", "uci": "e2e4",
                        "cls": "Mistake", "eval": -100, "is_user": True, "fen": AFTER_E4,
                        "explanation": "Simulated mistake.",
                    },
                    {
                        "ply": 2, "move_no": 1, "side": "b", "san": "e5", "uci": "e7e5",
                        "cls": "Good", "eval": 0, "is_user": False, "fen": AFTER_E5,
                        "explanation": "Solid reply.",
                    },
                ],
                "key_moments": [{
                    "kind": "mistake",
                    "cls": "Mistake",
                    "title": "Missed a better move",
                    "ply": 1,
                    "move_no": 1,
                    "side": "w",
                    "san": "e4",
                    "best_san": "d4",
                    "best_uci": "d2d4",
                    "fen_before": START_FEN,
                }],
            }),
        ),
    )
    page.locator("#username").fill("testplayer")
    page.locator('#search button[type="submit"]').click()
    expect(page.locator("#report")).to_be_visible()

    _install_deferred_grade(page)
    page.locator("#gameslist .gamerow button").first.click()
    expect(page.locator("#retryFb")).to_be_attached()

    # Submit a retry move, then leave the retry via Next before the grade returns.
    page.locator('#board .sq[data-sq="d2"]').click()
    page.locator('#board .sq[data-sq="d4"]').click()
    expect(page.locator("#retryFb")).to_contain_text("Checking…")
    assert page.evaluate("() => window.__gradeReqs.length") == 1

    page.locator("#navNext").click()
    expect(page.locator("#retryFb")).to_have_count(0)
    expect(page.locator("#moveinfo")).to_contain_text("Simulated mistake.")

    # Resolve the stale grade reply: no arrow should appear and no error should be thrown.
    page.evaluate("""() => window.__gradeReqs[0].resolve(200, {
      cls: 'Best', played_san: 'd4', played_uci: 'd2d4', eval_after: 40, comment: 'Good.',
    })""")
    page.wait_for_timeout(100)
    expect(page.locator("#board svg.arrows")).to_have_count(0)
    expect(page.locator("#moveinfo")).to_contain_text("Simulated mistake.")

    # Also test closing the review while a retry grade is in flight.
    page.locator("#keymoments .km").first.click()
    expect(page.locator("#retryFb")).to_be_attached()
    page.locator('#board .sq[data-sq="d2"]').click()
    page.locator('#board .sq[data-sq="d4"]').click()
    expect(page.locator("#retryFb")).to_contain_text("Checking…")
    assert page.evaluate("() => window.__gradeReqs.length") == 2

    page.locator("#reviewClose").click()
    expect(page.locator("#review")).to_be_hidden()
    page.evaluate("""() => window.__gradeReqs[1].resolve(200, {
      cls: 'Best', played_san: 'd4', played_uci: 'd2d4', eval_after: 40, comment: 'Good.',
    })""")
    page.wait_for_timeout(100)
    expect(page.locator("#board svg.arrows")).to_have_count(0)


def test_server_mode_no_due_cards_does_not_assume_empty_deck(page, stub_report):
    page.set_default_timeout(5000)
    stub_report(_minimal_report())
    page.route(
        "**/api/trainer/due*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"cards": [], "focus": None, "enabled": True}),
        ),
    )
    page.locator("#username").fill("testplayer")
    page.locator('#search button[type="submit"]').click()
    expect(page.locator("#report")).to_be_visible()

    page.locator("#tabPractice").click()
    msg = page.locator("#deckEmpty")
    expect(msg).to_be_visible()
    expect(msg).to_contain_text("No cards are due right now")
    expect(msg).not_to_have_text("Play and analyze a few games with Deep analysis on to build your deck.")


def test_board_invalid_fen_shows_message(page):
    page.set_default_timeout(5000)
    page.locator("#tabBoard").click()
    expect(page.locator("#sandbox")).to_be_visible()

    page.locator("#sFenIn").fill("abc")
    page.locator("#sFenLoad").click()
    expect(page.locator("#sFeedback .warnnote")).to_be_visible()
    expect(page.locator("#sFeedback")).to_contain_text("FEN")
    # Existing position on the board is preserved.
    expect(page.locator('#sboard .sq[data-sq="e1"] .pc.wK')).to_be_visible()

    # Valid FEN with an unusual (Chess960) castling field still loads.
    page.locator("#sFenIn").fill("4k3/8/8/8/8/8/8/4K3 b HAha - 0 1")
    page.locator("#sFenLoad").click()
    expect(page.locator('#sboard .sq[data-sq="e8"] .pc.bK')).to_be_visible()
    expect(page.locator('#sboard .sq[data-sq="e1"] .pc.wK')).to_be_visible()
    expect(page.locator('#sboard .sq[data-sq="d1"] .pc')).to_have_count(0)
    expect(page.locator("#sSideSel")).to_have_value("b")


def test_arrow_keys_move_focused_board_size_slider_in_review(page, stub_report):
    page.set_default_timeout(5000)
    stub_report(_minimal_report())
    page.route(
        "**/api/review*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "white": {"username": "testplayer"},
                "black": {"username": "opp"},
                "opening_name": "King's Pawn",
                "depth": 12,
                "acpl": 20,
                "summary": {"Good": 2},
                "initial_eval": 0,
                "moves": [
                    {"ply": 1, "move_no": 1, "side": "w", "san": "e4", "uci": "e2e4",
                     "cls": "Good", "eval": 20, "is_user": True, "fen": AFTER_E4},
                    {"ply": 2, "move_no": 1, "side": "b", "san": "e5", "uci": "e7e5",
                     "cls": "Good", "eval": 0, "is_user": False, "fen": AFTER_E5},
                ],
                "key_moments": [],
            }),
        ),
    )
    page.locator("#username").fill("testplayer")
    page.locator('#search button[type="submit"]').click()
    expect(page.locator("#report")).to_be_visible()
    page.locator("#gameslist .gamerow button").first.click()
    expect(page.locator("#review")).to_be_visible()
    expect(page.locator("#navLabel")).to_have_text("Start")

    slider = page.locator('#review .bsize input[type="range"]')
    slider.focus()
    initial = int(slider.input_value())

    page.keyboard.press("ArrowRight")
    expect(slider).to_have_value(str(initial + 10))
    expect(page.locator("#navLabel")).to_have_text("Start")

    page.keyboard.press("ArrowLeft")
    expect(slider).to_have_value(str(initial))
    expect(page.locator("#navLabel")).to_have_text("Start")

    page.keyboard.press("Escape")
    expect(page.locator("#review")).to_be_hidden()


def test_css_overrides_fixed(page, stub_report):
    page.set_default_timeout(5000)
    # 1. Logo mark keeps dark accent ink on the emerald square.
    brand_color = page.locator(".brandmark").evaluate("el => getComputedStyle(el).color")
    assert brand_color == "rgb(4, 33, 15)", f"Expected dark accent ink, got {brand_color}"

    # 2. Board size buttons are round with zero padding.
    page.locator("#tabBoard").click()
    expect(page.locator("#sandbox")).to_be_visible()
    bsize_styles = page.locator('.boardtools[data-board="sboard"] .bsize button').first.evaluate(
        """el => {
          const s = getComputedStyle(el);
          return {
            width: s.width, height: s.height, paddingTop: s.paddingTop,
            paddingLeft: s.paddingLeft, radius: s.borderTopLeftRadius,
          };
        }"""
    )
    assert bsize_styles == {
        "width": "30px",
        "height": "30px",
        "paddingTop": "0px",
        "paddingLeft": "0px",
        "radius": "50%",
    }, bsize_styles

    # 3. Modal heading with .mt keeps its 22px top margin.
    page.locator("#tabAnalysis").click()
    stub_report(_minimal_report())
    page.locator("#username").fill("testplayer")
    page.locator('#search button[type="submit"]').click()
    expect(page.locator("#report")).to_be_visible()
    page.locator('#skills .skill[data-key="time_management"]').click()
    expect(page.locator("#modal")).to_be_visible()
    mt = page.locator("#modalImproveH").evaluate("el => getComputedStyle(el).marginTop")
    assert mt == "22px", f"Expected 22px margin-top on #modalImproveH, got {mt}"
