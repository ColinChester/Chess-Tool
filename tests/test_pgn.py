import chess
import pytest

from chessstats.pgn import _base_increment, _clk_to_seconds, _opening_name, parse_game
from conftest import raw_game


@pytest.mark.parametrize("tc,expected", [
    ("180", (180, 0)),
    ("180+2", (180, 2)),
    ("1/86400", (86400, 0)),
    ("", (0, 0)),
    ("abc", (0, 0)),
    ("180+x", (0, 0)),
    ("x+2", (0, 0)),
    ("180+", (0, 0)),
    ("+2", (0, 0)),
])
def test_base_increment(tc, expected):
    assert _base_increment(tc) == expected


@pytest.mark.parametrize("comment,expected", [
    ("[%clk 0:03:00]", 180.0),
    ("[%clk 1:00:05.5]", 3605.5),
    ("no clock here", None),
    (None, None),
])
def test_clk_to_seconds(comment, expected):
    assert _clk_to_seconds(comment) == expected


def test_opening_name_trims_move_list():
    assert _opening_name(raw_game()) == "Kings Pawn Opening Wayward Queen Attack"


def test_parse_game_from_winner_view():
    pg = parse_game(raw_game(), "Alice")  # username match is case-insensitive
    assert pg is not None
    assert pg.user_color == chess.WHITE
    assert pg.user_result == "win"
    assert pg.user_rating == 1500 and pg.opp_rating == 1480
    assert (pg.base, pg.increment) == (180, 2)
    assert pg.eco == "C20"
    assert pg.total_plies == 7
    assert [m.san for m in pg.moves] == ["e4", "e5", "Qh5", "Nc6", "Bc4", "Nf6", "Qxf7#"]
    assert chess.Board(pg.final_fen).is_checkmate()
    assert not pg.lost_on_time


def test_parse_game_clock_and_time_spent():
    pg = parse_game(raw_game(), "alice")
    qh5 = pg.moves[2]
    assert qh5.clock == 175.0
    # 180 (prev) - 175 (now) + 2 (increment) = 7 seconds spent
    assert qh5.spent == pytest.approx(7.0)
    nc6 = pg.moves[3]
    assert nc6.spent == pytest.approx(180 - 178.5 + 2)


def test_parse_game_from_loser_view():
    pg = parse_game(raw_game(), "bob")
    assert pg.user_color == chess.BLACK
    assert pg.user_result == "loss"
    assert [m.san for m in pg.user_moves] == ["e5", "Nc6", "Nf6"]


@pytest.mark.parametrize("black_result,expected", [
    ("timeout", "loss"),
    ("resigned", "loss"),
    ("agreed", "draw"),
    ("stalemate", "draw"),
    ("win", "win"),
])
def test_result_mapping(black_result, expected):
    pg = parse_game(raw_game(black_result=black_result), "bob")
    assert pg.user_result == expected
    assert pg.lost_on_time == (black_result == "timeout")


def test_accuracies_follow_user_color():
    pg = parse_game(raw_game(accuracies={"white": 91.0, "black": 60.0}), "bob")
    assert (pg.user_accuracy, pg.opp_accuracy) == (60.0, 91.0)


def test_parse_game_rejects_other_users_and_missing_pgn():
    assert parse_game(raw_game(), "carol") is None
    assert parse_game(raw_game(pgn=""), "alice") is None


def _pgn_of_length(plies):
    """Knights shuffling back and forth, cut off after `plies` half-moves."""
    sans = (["Nf3", "Nf6", "Ng1", "Ng8"] * 10)[:plies]
    return "\n" + " ".join(f"{i // 2 + 1}. {s}" if i % 2 == 0 else s
                           for i, s in enumerate(sans)) + " *\n"


@pytest.mark.parametrize("plies,expected", [(29, False), (30, True)])
def test_reached_move15_needs_thirty_plies(plies, expected):
    pg = parse_game(raw_game(pgn=_pgn_of_length(plies)), "alice")
    assert pg.total_plies == plies
    assert pg.reached_move15 is expected


@pytest.mark.parametrize("extra,expected", [
    ({}, True),
    ({"time_class": "daily", "time_control": "1/86400"}, False),
    ({"time_control": None}, False),
    ({"time_class": None, "time_control": None}, False),
])
def test_has_live_clock_from_raw_game(extra, expected):
    assert parse_game(raw_game(**extra), "alice").has_live_clock is expected
