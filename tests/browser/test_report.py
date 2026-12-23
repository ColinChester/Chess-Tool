"""Browser tests for the Analysis tab report rendering and XSS escaping."""
from __future__ import annotations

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
