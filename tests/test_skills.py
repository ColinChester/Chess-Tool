"""The six skill scores, on hand-built games so the expected numbers are exact."""
import chess
import pytest

from chessstats.analysis import (
    analyze,
    score_advantage_capitalization,
    score_endgames,
    score_openings,
    score_resourcefulness,
    score_tactics,
    score_time_management,
)
from chessstats.engine import GameEval
from chessstats.pgn import MoveInfo, ParsedGame

START_FEN = chess.STARTING_FEN
KR_VS_K_FEN = "8/8/8/4k3/8/8/8/R3K3 w - - 0 60"  # bare endgame


def game(uuid, result, *, color=chess.WHITE, plies=60, fen=START_FEN, opening="Italian Game",
         user_acc=None, opp_acc=None, base=180, moves=None, lost_on_time=False, end_time=0):
    return ParsedGame(
        uuid=uuid, user_result=result, user_color=color, total_plies=plies, final_fen=fen,
        opening_name=opening, user_accuracy=user_acc, opp_accuracy=opp_acc, base=base,
        moves=moves or [], lost_on_time=lost_on_time, user_rating=1500, end_time=end_time,
    )


# --- Openings --------------------------------------------------------------

def test_openings_score_is_overall_score_rate():
    games = [game("a", "win"), game("b", "win"), game("c", "draw"), game("d", "loss")]
    s = score_openings(games)
    assert s["key"] == "openings"
    assert s["score"] == 62.5  # (1 + 1 + 0.5 + 0) / 4


def test_openings_best_and_worst_need_three_games():
    games = ([game(f"i{i}", "win", opening="Italian Game") for i in range(3)]
             + [game(f"s{i}", "loss", opening="Sicilian Defense") for i in range(3)]
             + [game("x", "loss", opening="London System")])
    stats = score_openings(games)["stats"]
    assert stats["distinct_openings"] == 2
    assert stats["best_opening"]["name"] == "Italian Game"
    assert stats["worst_opening"]["name"] == "Sicilian Defense"


# --- Tactics ---------------------------------------------------------------

def test_tactics_from_accuracy_and_quick_results():
    games = [game("a", "win", plies=30, user_acc=75.0),
             game("b", "loss", plies=90, user_acc=75.0)]
    s = score_tactics(games)
    # acc component (75-50)*2.4 = 60; one quick win, no quick losses -> share 1.0
    assert s["score"] == pytest.approx(0.7 * 60 + 0.3 * 100)
    assert s["confidence"] == "estimate"
    assert s["stats"]["quick_wins"] == 1 and s["stats"]["quick_losses"] == 0


def test_tactics_without_accuracy_is_low_confidence():
    s = score_tactics([game("a", "loss", plies=20)])
    assert s["score"] == 0.0
    assert s["confidence"] == "low"


def test_tactics_with_engine_evals():
    games = [game("a", "win")]
    evals = {"a": GameEval(uuid="a", user_cpl=30.0, user_blunders=1)}
    s = score_tactics(games, evals)
    assert s["confidence"] == "high"
    assert s["score"] == pytest.approx(100 - 30 * 0.8 - 6)


# --- Endgames --------------------------------------------------------------

def test_endgames_counts_only_endgame_finishes():
    games = [game("a", "win", fen=KR_VS_K_FEN), game("b", "draw", fen=KR_VS_K_FEN),
             game("c", "loss", fen=START_FEN, plies=40)]  # middlegame loss is ignored
    s = score_endgames(games)
    assert s["score"] == 75.0
    assert s["stats"]["games_reached_endgame"] == 2


def test_endgames_with_none_reached_defaults_to_50():
    s = score_endgames([game("a", "loss", plies=40)])
    assert s["score"] == 50.0 and s["confidence"] == "low"


def test_endgames_with_engine_evals_rewards_saving_lost_endings():
    games = [game("a", "draw")]
    evals = {"a": GameEval(uuid="a", reached_endgame=True, endgame_entry_eval=-300)}
    s = score_endgames(games, evals)
    assert s["confidence"] == "high"
    assert s["score"] == 75.0  # 0.5 + 0.5 * 0.5


# --- Advantage capitalization ---------------------------------------------

def test_advantage_capitalization_proxy():
    games = [game("a", "win", user_acc=90, opp_acc=70),
             game("b", "draw", user_acc=88, opp_acc=75),
             game("c", "loss", user_acc=70, opp_acc=72)]  # not clearly ahead
    s = score_advantage_capitalization(games)
    assert s["score"] == 50.0
    assert s["stats"]["qualifying_games"] == 2
    assert s["stats"]["converted_wins"] == 1


def test_advantage_capitalization_without_data():
    s = score_advantage_capitalization([game("a", "win")])
    assert s["score"] == 50.0 and s["confidence"] == "low"


def test_advantage_capitalization_with_engine_evals():
    games = [game("a", "win"), game("b", "draw"), game("c", "loss")]
    evals = {"a": GameEval(max_adv=300), "b": GameEval(max_adv=200), "c": GameEval(max_adv=50)}
    s = score_advantage_capitalization(games, evals)
    assert s["confidence"] == "high"
    assert s["score"] == 50.0


# --- Resourcefulness -------------------------------------------------------

def test_resourcefulness_proxy_scales_save_rate():
    games = [game("a", "draw", user_acc=60, opp_acc=80),
             game("b", "loss", user_acc=60, opp_acc=85)]
    s = score_resourcefulness(games)
    assert s["stats"]["save_pct"] == 50.0
    assert s["score"] == 80.0  # 50 * 1.6


def test_resourcefulness_with_engine_evals_is_clamped():
    games = [game("a", "win"), game("b", "draw")]
    evals = {"a": GameEval(min_adv=-400), "b": GameEval(min_adv=-200)}
    s = score_resourcefulness(games, evals)
    assert s["score"] == 100.0  # 100% * 2.2, clamped


# --- Time management -------------------------------------------------------

def _clocked_moves(user_clocks, color=chess.WHITE):
    return [MoveInfo(ply=i * 2 + 1, color=color, san="e4", clock=c, spent=2.0)
            for i, c in enumerate(user_clocks)]


def test_time_management_perfect_when_never_short_on_time():
    g = game("a", "win", moves=_clocked_moves([170, 160, 150]))
    s = score_time_management([g])
    assert s["score"] == 100.0
    assert s["stats"]["avg_seconds_per_move"] == 2.0


def test_time_management_penalizes_flagging_and_scrambles():
    flagged = game("a", "loss", lost_on_time=True, moves=_clocked_moves([100, 15, 3, 1]))
    clean = game("b", "win", moves=_clocked_moves([170, 160]))
    s = score_time_management([flagged, clean])
    stats = s["stats"]
    assert stats["lost_on_time"] == 1
    assert stats["lost_on_time_pct"] == 50.0
    assert stats["time_scramble_games_pct"] == 50.0
    # 2 of 6 user moves under 5s
    expected = 100 - 0.5 * 220 - 0.5 * 70 - (2 / 6) * 120
    assert s["score"] == max(0.0, round(expected, 1))


def test_time_management_ignores_untimed_games():
    s = score_time_management([game("a", "win", base=0)])
    assert s["stats"]["games_analyzed"] == 0


# --- Whole analysis --------------------------------------------------------

def test_analyze_returns_all_six_skills_in_range():
    games = [game(str(i), r, user_acc=70 + i, opp_acc=72, end_time=i,
                  moves=_clocked_moves([170, 100]))
             for i, r in enumerate(["win", "loss", "draw", "win", "win"])]
    out = analyze(games)
    keys = [s["key"] for s in out["skills"]]
    assert sorted(keys) == sorted([
        "openings", "tactics", "endgames", "advantage_capitalization",
        "resourcefulness", "time_management",
    ])
    assert all(0 <= s["score"] <= 100 for s in out["skills"])
    assert out["overall"]["games"] == 5
    assert out["overall"]["current_streak"] == {"type": "win", "length": 2}
    assert out["engine_used"] is False
    assert len(out["tips"]) >= 3
