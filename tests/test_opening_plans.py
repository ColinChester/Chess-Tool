"""Every plan in OPENING_PLANS must be reachable from the opening names chess.com
sends. Those come from a web address, so they have no punctuation, and a line
can be filed under another opening's name."""
import pytest

from chessstats.details import OPENING_PLANS, _opening_plan
from chessstats.pgn import _opening_name

PLANS = dict(OPENING_PLANS)

# For each plan, the address chess.com uses for its opening. A new plan needs one
# too: copy it from the opening's page on chess.com/openings, don't derive it
# from the plan's name.
ADDRESS = {
    "Sicilian": "Sicilian-Defense",
    "Petrov": "Petrovs-Defense",
    "Philidor": "Philidor-Defense",
    "Pirc": "Pirc-Defense-2.d4-Nf6",
    "Modern Defense": "Modern-Defense",
    "Caro": "Caro-Kann-Defense",
    "French": "French-Defense",
    "Scandinavian": "Scandinavian-Defense",
    "Alekhine": "Alekhines-Defense",
    "Italian": "Italian-Game",
    "Ruy Lopez": "Ruy-Lopez-Opening",
    "Vienna": "Vienna-Game",
    "Scotch": "Scotch-Game",
    "King's Gambit": "Kings-Gambit",
    "Four Knights": "Four-Knights-Game",
    "Queen's Gambit Declined": "Queens-Gambit-Declined",
    "Queen's Gambit Declined Albin": "Queens-Gambit-Declined-Albin-Countergambit",
    "Queen's Gambit Declined Chigorin": "Queens-Gambit-Declined-Chigorin-Defense",
    "Queen's Gambit Declined Baltic": "Queens-Gambit-Declined-Baltic-Pseudo-Slav-Defense",
    "Queen's Gambit": "Queens-Gambit",
    "Slav": "Slav-Defense",
    "London": "London-System",
    "English": "English-Opening",
    "King's Pawn": "Kings-Pawn-Opening",
    "King's Pawn Opening King's Knight": "Kings-Pawn-Opening-Kings-Knight-Variation",
    "Englund": "Englund-Gambit",
    "Bishop's Opening": "Bishops-Opening",
    "Van't Kruijs": "Vant-Kruijs-Opening-1...e5",
    "Italian Game Hungarian": "Italian-Game-Hungarian-Defense",
}


def _plan(address, color="White"):
    name = _opening_name({"pgn": f'[ECOUrl "https://www.chess.com/openings/{address}"]'})
    assert name
    return _opening_plan(name, color)


def _expected(key, color="White"):
    plans = PLANS[key]
    return plans.get("w" if color == "White" else "b") or plans["any"]


def test_every_plan_has_an_address():
    assert set(ADDRESS) == set(PLANS) and len(PLANS) == len(OPENING_PLANS)


@pytest.mark.parametrize("color", ["White", "Black"])
@pytest.mark.parametrize("key", list(PLANS))
def test_every_plan_is_found_by_its_chesscom_name(key, color):
    assert _plan(ADDRESS[key], color) == _expected(key, color)


@pytest.mark.parametrize("address, key", [
    ("Ruy-Lopez-Opening-Morphy-Defense-Modern-Steinitz-Defense", "Ruy Lopez"),
    ("Alekhines-Defense-Modern-Variation", "Alekhine"),
    ("Scandinavian-Defense-Modern-Variation", "Scandinavian"),
    ("Kings-Gambit-Accepted-Modern-Defense", "King's Gambit"),
    ("Queens-Gambit-Declined-Vienna-Variation", "Queen's Gambit Declined"),
    ("Queens-Gambit-Accepted", "Queen's Gambit"),
    ("English-Opening-Caro-Kann-Defensive-System", "English"),
    ("Kings-Pawn-Opening-Wayward-Queen-Attack-2...Nc6-3.Bc4", "King's Pawn"),
])
def test_a_line_gets_the_plan_of_its_own_opening(address, key):
    assert _plan(address) == _expected(key)


def test_a_modern_variation_is_not_a_modern_defense():
    general = _opening_plan("Some Other Opening", "Black")
    assert _plan("Benoni-Defense-Modern-Variation-4.Nc3-exd5-5.cxd5-d6", "Black") == general


@pytest.mark.parametrize("key", [
    "King's Gambit", "Queen's Gambit", "Queen's Gambit Declined", "Bishop's Opening", "Van't Kruijs",
    "Italian Game Hungarian", "English", "Vienna", "Scotch", "Four Knights", "Slav"])
def test_an_opening_with_opposite_aims_has_advice_for_each_side(key):
    assert _plan(ADDRESS[key], "White") != _plan(ADDRESS[key], "Black")


@pytest.mark.parametrize("phrase", [
    "you're scoring", "your evals", "your losses", "the leak comes later",
])
def test_opening_plans_do_not_claim_unmeasured_results(phrase):
    for key, plans in PLANS.items():
        for side, text in plans.items():
            assert phrase not in text.lower(), f"{key} ({side}) claims {phrase!r}"
