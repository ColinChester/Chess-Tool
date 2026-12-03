"""Choosing the key moments that lead a game review."""
from chessstats.engine import START_FEN, select_key_moments


def mv(ply, cls="Good", cpl=0, cause=None, user=True, expl=None):
    coach = {"cause": cause, "cause_label": cause.replace("_", " ").title()} if cause else None
    return {"ply": ply, "move_no": (ply + 1) // 2, "side": "w" if ply % 2 else "b",
            "san": f"m{ply}", "uci": "e2e4", "fen": f"fen{ply}", "cls": cls, "cpl": cpl,
            "is_user": user, "best_uci": "d2d4", "best_san": "d4", "coach": coach,
            "explanation": expl}


GAME = [
    mv(1), mv(2, user=False),
    mv(3, "Mistake", 150, "hung_piece"), mv(4, "Blunder", 900, user=False),
    mv(5, "Blunder", 700, "ignored_threat"), mv(6, user=False),
    mv(7, "Mistake", 120, "hung_piece"), mv(8, user=False),
    mv(9, "Inaccuracy", 60), mv(10, user=False),
    mv(11, "Best", 0, expl="Best move — Nxe5 captures material (+2.0)."), mv(12, user=False),
    mv(13, "Best", 0),
]


def test_biggest_pattern_and_good_in_game_order():
    km = select_key_moments(GAME)
    assert [(k["kind"], k["ply"]) for k in km] == [("pattern", 3), ("biggest", 5), ("good", 11)]
    assert km[0]["title"] == "Pattern to work on: hung piece"
    assert km[0]["fen_before"] == "fen2"


def test_focus_habit_wins_when_it_occurs():
    km = select_key_moments(GAME, focus_cause="ignored_threat")
    kinds = {k["kind"]: k["ply"] for k in km}
    # The biggest mistake is the focus cause itself, so the pattern slot
    # cannot reuse it; it falls back to nothing new.
    assert kinds["biggest"] == 5 and "pattern" not in kinds
    km = select_key_moments(GAME, focus_cause="hung_piece")
    assert next(k for k in km if k["kind"] == "pattern")["title"].startswith("Your focus habit")


def test_opponent_moves_and_inaccuracies_are_ignored_and_capped():
    km = select_key_moments(GAME, limit=2)
    assert len(km) == 2 and all(k["ply"] % 2 == 1 for k in km)
    assert select_key_moments([mv(1, user=False, cls="Blunder", cpl=900)]) == []


def test_first_move_uses_start_position():
    km = select_key_moments([mv(1, "Blunder", 300, "hung_piece")])
    assert km[0]["fen_before"] == START_FEN
