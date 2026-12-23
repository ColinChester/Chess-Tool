"""Browser tests for the Analysis tab report rendering and XSS escaping."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect


def _make_report(*, username: str = "testplayer", display_name: str = "Test Player") -> dict:
    return {
        "overall_skill": 62.4,
        "engine_used": False,
        "focus_habit": None,
        "player": {
            "username": username,
            "name": display_name,
            "avatar": None,
            "url": f"https://www.chess.com/member/{username}",
            "country": "US",
            "title": "FM",
            "ratings": {
                "blitz": {"rating": 1540, "best": 1610, "record": {"w": 10, "l": 8, "d": 2}},
                "rapid": {"rating": 1620, "best": 1680, "record": {"w": 5, "l": 3, "d": 1}},
            },
        },
        "overall": {
            "wins": 12,
            "draws": 3,
            "losses": 5,
            "score_pct": 67.5,
            "rating_series": [
                {"t": 1700000000, "r": 1500},
                {"t": 1700001000, "r": 1520},
                {"t": 1700002000, "r": 1540},
            ],
        },
        "skills": [
            {
                "key": "time_management",
                "label": "Time Management",
                "score": 72,
                "confidence": "high",
                "stats": {
                    "games_analyzed": 20,
                    "lost_on_time_pct": 5,
                    "time_scramble_games_pct": 15,
                    "avg_seconds_per_move": 6.4,
                },
            },
            {
                "key": "openings",
                "label": "Openings",
                "score": 65,
                "confidence": "estimate",
                "stats": {
                    "distinct_openings": 2,
                    "best_opening": {"name": "Italian Game", "score_pct": 75},
                    "worst_opening": {"name": "Sicilian Defense", "score_pct": 40},
                    "top_families": [
                        {"name": "Italian Game", "games": 8, "score_pct": 75, "avg_accuracy": 82.1},
                        {"name": "Sicilian Defense", "games": 5, "score_pct": 40, "avg_accuracy": 71.4},
                    ],
                },
            },
            {
                "key": "endgames",
                "label": "Endgames",
                "score": 58,
                "confidence": "medium",
                "stats": {"games_reached_endgame": 9, "endgame_score_pct": 55.6},
            },
            {
                "key": "advantage_capitalization",
                "label": "Advantage Capitalization",
                "score": 61,
                "confidence": "estimate",
                "stats": {"qualifying_games": 10, "converted_wins": 7, "conversion_pct": 70},
            },
            {
                "key": "resourcefulness",
                "label": "Resourcefulness",
                "score": 48,
                "confidence": "estimate",
                "stats": {"qualifying_games": 6, "points_saved_games": 2, "save_pct": 33.3},
            },
            {
                "key": "tactics",
                "label": "Tactics",
                "score": 54,
                "confidence": "estimate",
                "stats": {"avg_accuracy": 78.5, "quick_wins": 3, "quick_losses": 2},
            },
        ],
        "tips": [
            {
                "skill": "Resourcefulness",
                "priority": "high",
                "text": "You saved 2 of 6 worse positions.",
                "rationale": ["Defending worse positions preserves points."],
                "steps": ["Look for counterplay before resigning."],
            },
            {
                "skill": "Openings",
                "priority": "medium",
                "text": "Your Sicilian Defense scores 40% over 5 games.",
                "rationale": ["Review your early replies against 2.Nf3."],
                "steps": ["Drill central development."],
            },
        ],
        "games": [
            {
                "uuid": "game-1",
                "url": "https://www.chess.com/game/live/1",
                "end_time": 1700002000,
                "time_class": "blitz",
                "opening_name": "Italian Game",
                "color": "white",
                "result": "win",
                "user_rating": 1540,
                "opp_rating": 1515,
                "plies": 54,
            },
            {
                "uuid": "game-2",
                "url": "https://www.chess.com/game/live/2",
                "end_time": 1700001000,
                "time_class": "rapid",
                "opening_name": "Sicilian Defense",
                "color": "black",
                "result": "resigned",
                "user_rating": 1620,
                "opp_rating": 1635,
                "plies": 42,
            },
        ],
        "details": {},
        "meta": {
            "games_analyzed": 20,
            "engine_games": 0,
            "requested_limit": 60,
            "time_class_filter": None,
            "engine_available": False,
            "generated_at": 1700002000,
        },
    }


def _submit_username(page, username: str) -> None:
    page.locator("#username").fill(username)
    page.locator('#search button[type="submit"]').click()
    expect(page.locator("#report")).to_be_visible()


def test_analysis_tab_renders_report(page, stub_report):
    stub_report(_make_report())
    _submit_username(page, "testplayer")

    expect(page.locator("#error")).to_be_hidden()
    expect(page.locator("#loading")).to_be_hidden()
    expect(page.locator("#pname")).to_contain_text("Test Player")
    expect(page.locator("#pname")).to_contain_text("@testplayer")
    expect(page.locator("#overallScore")).to_have_text("62")

    skills = page.locator("#skills .skill")
    expect(skills).to_have_count(6)
    expect(page.locator("#skills")).to_contain_text("Time Management")
    expect(page.locator("#skills")).to_contain_text("Openings")
    expect(page.locator("#skills")).to_contain_text("Tactics")

    openings_rows = page.locator("#openings table.optable tbody tr")
    expect(openings_rows).to_have_count(2)
    expect(page.locator("#openings")).to_contain_text("Italian Game")
    expect(page.locator("#openings")).to_contain_text("Sicilian Defense")

    tips = page.locator("#tips .tip")
    expect(tips).to_have_count(2)
    expect(page.locator("#tips")).to_contain_text("You saved 2 of 6 worse positions.")

    games = page.locator("#gameslist .gamerow")
    expect(games).to_have_count(2)
    expect(page.locator("#gameslist")).to_contain_text("Italian Game")
    expect(page.locator("#gameslist")).to_contain_text("Sicilian Defense")
    expect(page.locator("#metafoot")).to_contain_text("Analyzed 20 games")


def test_display_name_xss_renders_as_plain_text(page, stub_report):
    payload = '<img src=x onerror="window.__xssFlag = true">'
    stub_report(_make_report(display_name=payload))
    _submit_username(page, "testplayer")

    pname = page.locator("#pname")
    expect(pname).to_contain_text(payload)
    expect(pname.locator("img")).to_have_count(0)
    assert page.evaluate("() => window.__xssFlag === true") is False


def _skill(report: dict, key: str) -> dict:
    return next(s for s in report["skills"] if s["key"] == key)


def _open_panel(page, key: str) -> None:
    page.locator(f'#skills .skill[data-key="{key}"]').click()
    expect(page.locator("#modal")).to_be_visible()


# ---- Chart.js missing ----

BARS = {"win": 50, "draw": 10, "lose": 40}
WIN_RATE = {
    "label": "Win Rate",
    "data": {"white": BARS, "black": BARS, "both": BARS},
    "interpretation": [{"status": "good", "title": "Solid", "text": "Even with both colours."}],
    "how_to_improve": ["Keep going."],
}
CHART_NOTE = "Chart unavailable"


def test_report_shows_without_charts_when_chartjs_fails_to_load(page, stub_report):
    page.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
    page.reload()
    assert page.evaluate("typeof window.Chart") == "undefined"
    report = _make_report()
    report["details"] = {"win_rate": WIN_RATE}
    stub_report(report)
    _submit_username(page, "testplayer")

    expect(page.locator("#error")).to_be_hidden()
    expect(page.locator("#overallScore")).to_have_text("62")
    expect(page.locator("#skills .skill")).to_have_count(6)
    expect(page.locator("#gameslist .gamerow")).to_have_count(2)
    for canvas in ("radar", "rating"):
        expect(page.locator(f"#{canvas}")).to_be_hidden()
        expect(page.locator(f"#{canvas}Note")).to_be_visible()
        expect(page.locator(f"#{canvas}Note")).to_contain_text(CHART_NOTE)

    page.locator("#recordCard").click()
    expect(page.locator("#modalCanvas")).to_be_hidden()
    expect(page.locator("#modalCanvasNote")).to_contain_text(CHART_NOTE)
    expect(page.locator("#modalInterp")).to_contain_text("Even with both colours.")

    # A tip has no chart, so it must not inherit the note.
    page.locator("#modalClose").click()
    page.locator("#tips .tip").first.click()
    expect(page.locator("#modal")).to_be_visible()
    expect(page.locator("#modalCanvasNote")).to_be_hidden()


def test_charts_have_no_note_when_chartjs_loads(page, stub_report):
    stub_report(_make_report())
    _submit_username(page, "testplayer")
    for canvas in ("radar", "rating"):
        expect(page.locator(f"#{canvas}")).to_be_visible()
        expect(page.locator(f"#{canvas}Note")).to_be_hidden()


# ---- placeholder results ----

NO_CLOCK_NOTE = "Need live (non-daily) games with clock data."


def _without_live_games(report: dict) -> dict:
    tm = _skill(report, "time_management")
    tm.update(score=50, confidence="low",
              stats={"games_analyzed": 0, "lost_on_time": 0, "note": NO_CLOCK_NOTE})
    return report


def test_time_card_explains_missing_live_games(page, stub_report):
    stub_report(_without_live_games(_make_report()))
    _submit_username(page, "testplayer")
    card = page.locator('#skills .skill[data-key="time_management"]')
    expect(card.locator(".detail")).to_have_text(NO_CLOCK_NOTE)


def test_time_panel_hides_empty_chart(page, stub_report):
    report = _without_live_games(_make_report())
    report["details"] = {"time_management": {
        "label": "Time Management", "phases": {"opening": 0, "middlegame": 0, "endgame": 0}},
        "openings": {"label": "Openings", "engine_required": True}}
    stub_report(report)
    _submit_username(page, "testplayer")
    _open_panel(page, "time_management")
    expect(page.locator("#modalCanvas")).to_be_hidden()
    expect(page.locator("#modalCanvasNote")).to_have_text("No clock data to chart.")

    # Another panel without a chart must not inherit the note.
    page.locator("#modalClose").click()
    _open_panel(page, "openings")
    expect(page.locator("#modalCanvas")).to_be_hidden()
    expect(page.locator("#modalCanvasNote")).to_be_hidden()


def test_time_panel_keeps_chart_with_partial_data(page, stub_report):
    report = _make_report()
    report["details"] = {"time_management": {
        "label": "Time Management", "phases": {"opening": 0, "middlegame": 4.2, "endgame": 0}}}
    stub_report(report)
    _submit_username(page, "testplayer")
    _open_panel(page, "time_management")
    expect(page.locator("#modalCanvas")).to_be_visible()
    expect(page.locator("#modalCanvasNote")).to_be_hidden()


def _openings_panel(move15: dict) -> dict:
    return {"label": "Openings", "engine_required": False, "move15": move15,
            "white_openings": [{"name": "Italian Game", "games": 4, **BARS}],
            "black_openings": []}


def test_openings_panel_hides_chart_without_move15_games(page, stub_report):
    report = _make_report()
    report["details"] = {
        "openings": _openings_panel({"both": None, "white": None, "black": None}),
        "win_rate": WIN_RATE,
    }
    stub_report(report)
    _submit_username(page, "testplayer")
    _open_panel(page, "openings")
    expect(page.locator("#modalCanvas")).to_be_hidden()
    expect(page.locator("#modalExtra")).to_contain_text("Italian Game")

    # The panels share one canvas: the next one gets its chart back.
    page.locator("#modalClose").click()
    page.locator("#recordCard").click()
    expect(page.locator("#modalCanvas")).to_be_visible()


def test_openings_panel_keeps_chart_for_a_level_score(page, stub_report):
    report = _make_report()
    report["details"] = {"openings": _openings_panel({"both": 0, "white": 0, "black": None})}
    stub_report(report)
    _submit_username(page, "testplayer")
    _open_panel(page, "openings")
    expect(page.locator("#modalCanvas")).to_be_visible()


NO_DATA_STATS = {
    "time_management": {"games_analyzed": 0, "note": NO_CLOCK_NOTE},
    "endgames": {"games_reached_endgame": 0, "note": "Too few endgames seen."},
    "advantage_capitalization": {"qualifying_games": 0, "note": "Need accuracy data."},
    "resourcefulness": {"qualifying_games": 0, "note": "Need accuracy data."},
    "tactics": {"avg_accuracy": None, "quick_wins": 0, "quick_losses": 0},
}


def test_practice_ignores_placeholder_scores_for_lowest_skill(page, stub_report):
    """Every skill but Openings (65) is a 50 with nothing behind it."""
    report = _make_report()
    for key, stats in NO_DATA_STATS.items():
        _skill(report, key).update(score=50, confidence="low", stats=stats)
    stub_report(report)
    _submit_username(page, "testplayer")
    page.locator("#tabPractice").click()
    expect(page.locator("#practicePersonal")).to_contain_text("lowest skill area is Openings (65)")


@pytest.mark.parametrize("key, stats", [
    ("tactics", {"avg_accuracy": None, "quick_wins": 0, "quick_losses": 3}),
    ("tactics", {"avg_accuracy": 51.0, "quick_wins": 0, "quick_losses": 0}),
    ("tactics", {"avg_cpl": 90, "blunders_per_game": 0, "mistakes_per_game": 0}),
    ("time_management", {"games_analyzed": 1}),
    ("endgames", {"games_reached_endgame": 1}),
    ("advantage_capitalization", {"qualifying_games": 1}),
    ("resourcefulness", {"qualifying_games": 1}),
])
def test_practice_still_names_a_low_score_that_has_data(page, stub_report, key, stats):
    report = _make_report()
    skill = _skill(report, key)
    skill.update(score=12, confidence="low", stats=stats)
    stub_report(report)
    _submit_username(page, "testplayer")
    page.locator("#tabPractice").click()
    expect(page.locator("#practicePersonal")).to_contain_text(
        f"lowest skill area is {skill['label']} (12)")
