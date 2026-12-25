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
from chessstats.details import build_details, enrich_tips, openings_detail, time_detail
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

def test_openings_without_engine_is_an_estimate_from_results():
    games = [game("a", "win"), game("b", "win"), game("c", "draw"), game("d", "loss")]
    s = score_openings(games)
    assert s["key"] == "openings"
    assert s["score"] == 62.5  # (1 + 1 + 0.5 + 0) / 4
    assert s["confidence"] == "estimate"


def test_openings_with_engine_ignores_the_result():
    # Lost both games, but came out of the opening exactly level.
    games = [game("a", "loss"), game("b", "loss")]
    evals = {"a": GameEval(move15_eval=0), "b": GameEval(move15_eval=0)}
    s = score_openings(games, evals)
    assert s["score"] == 50.0
    assert s["confidence"] == "high"
    assert s["stats"]["games_scored"] == 2


def test_openings_engine_score_follows_the_move15_eval():
    def score(cp):
        return score_openings([game("a", "draw")], {"a": GameEval(move15_eval=cp)})["score"]
    assert score(100) == pytest.approx(64.0, abs=0.1)
    assert score(-100) == pytest.approx(36.0, abs=0.1)


@pytest.mark.parametrize("cp,expected", [(-1_000_000, 0), (1_000_000, 100)])
def test_openings_score_survives_absurd_evals(cp, expected):
    s = score_openings([game("a", "draw")], {"a": GameEval(move15_eval=cp)})
    assert s["score"] == pytest.approx(expected, abs=0.5)


def test_openings_scores_only_the_evaluated_games():
    # The deep pass covers the newest games only; the rest have no eval.
    games = [game("a", "draw"), game("b", "win"), game("c", "win")]
    s = score_openings(games, {"a": GameEval(move15_eval=0)})
    assert s["score"] == 50.0
    assert s["stats"]["games_scored"] == 1


def test_openings_one_extreme_eval_counts_as_one_game():
    games = [game(str(i), "draw") for i in range(10)]
    evals = {str(i): GameEval(move15_eval=0) for i in range(10)}
    evals["0"] = GameEval(move15_eval=-100_000)
    # Nine level games and one lost one: at worst (9 * 50 + 0) / 10.
    assert score_openings(games, evals)["score"] == 45.0


def test_openings_engine_score_skips_games_that_ended_before_move_15():
    # move15_eval of a short game is its final position, here a mate.
    games = [game("mate", "win", plies=29), game("full", "loss", plies=30)]
    evals = {"mate": GameEval(move15_eval=1000), "full": GameEval(move15_eval=0)}
    s = score_openings(games, evals)
    assert s["score"] == 50.0
    assert s["stats"]["games_scored"] == 1


def test_openings_falls_back_to_results_when_every_evaluated_game_is_short():
    s = score_openings([game("a", "win", plies=7)], {"a": GameEval(move15_eval=1000)})
    assert s["score"] == 100.0 and s["confidence"] == "estimate"


def test_analyze_scores_openings_from_engine_evals():
    out = analyze([game("a", "loss")], {"a": GameEval(uuid="a", move15_eval=0)})
    assert next(s for s in out["skills"] if s["key"] == "openings")["score"] == 50.0


def test_openings_panel_skips_games_that_ended_before_move_15():
    games = [game("mate", "win", plies=7), game("full", "loss")]
    evals = {"mate": GameEval(move15_eval=1000), "full": GameEval(move15_eval=-50)}
    assert openings_detail(games, evals)["move15"]["both"] == -0.5


def test_openings_panel_averages_each_colour_and_opening_separately():
    games = [game("w", "win"), game("w2", "win"),  # w2 has no eval
             game("b", "loss", color=chess.BLACK, plies=30, opening="French Defense"),
             game("b_short", "win", color=chess.BLACK, plies=7, opening="Sicilian Defense")]
    evals = {"w": GameEval(move15_eval=80), "b": GameEval(move15_eval=-40),
             "b_short": GameEval(move15_eval=1000)}
    d = openings_detail(games, evals)
    assert d["move15"] == {"both": 0.2, "white": 0.8, "black": -0.4}
    assert d["white_openings"][0]["move15"] == 0.8
    black_by_name = {row["name"]: row["move15"] for row in d["black_openings"]}
    assert black_by_name == {"French Defense": -0.4, "Sicilian Defense": None}


def test_openings_panel_explains_when_no_game_reached_move_15():
    d = openings_detail([game("a", "win", plies=7)], {"a": GameEval(move15_eval=1000)})
    assert d["move15"]["both"] is None
    assert "move 15" in d["interpretation"][0]["text"]


def test_openings_best_and_worst_need_three_games():
    games = ([game(f"i{i}", "win", opening="Italian Game") for i in range(3)]
             + [game(f"s{i}", "loss", opening="Sicilian Defense") for i in range(3)]
             + [game("x", "loss", opening="London System")])
    stats = score_openings(games)["stats"]
    assert stats["distinct_openings"] == 3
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


def _daily_game(uuid="d", **kw):
    """A correspondence game: 1 day per move, clocks in the thousands of seconds."""
    moves = [MoveInfo(ply=i * 2 + 1, color=chess.WHITE, san="e4", clock=c, spent=86400.0 - c)
             for i, c in enumerate([80000, 5000, 3])]
    g = game(uuid, kw.pop("result", "loss"), base=86400, moves=moves, **kw)
    g.time_class, g.time_control = "daily", "1/86400"
    return g


def test_time_management_ignores_daily_games():
    live = game("a", "win", moves=_clocked_moves([170, 160, 150]))
    assert (score_time_management([live, _daily_game(lost_on_time=True)])
            == score_time_management([live]))


def test_time_management_recognizes_daily_games_by_time_control():
    g = _daily_game()
    g.time_class = ""
    assert score_time_management([g])["stats"]["games_analyzed"] == 0


@pytest.mark.parametrize("games", [
    [_daily_game(lost_on_time=True)],
    [game("a", "win", base=0)],
    [game("a", "win", moves=_clocked_moves([None, None]))],  # PGN without %clk
    [],
])
def test_time_management_is_neutral_without_live_games(games):
    s = score_time_management(games)
    assert s["score"] == 50.0 and s["confidence"] == "low"
    assert s["stats"]["games_analyzed"] == 0
    assert "live" in s["stats"]["note"]


def test_time_panel_ignores_daily_games():
    live = game("a", "win", moves=_clocked_moves([170, 160, 150]))
    assert time_detail([live, _daily_game(lost_on_time=True)]) == time_detail([live])


def test_time_panel_is_neutral_without_live_games():
    d = time_detail([_daily_game()])
    assert d["lost_on_time"] == 0
    assert [i["status"] for i in d["interpretation"]] == ["neutral"]
    assert "live" in d["interpretation"][0]["text"]


def test_tips_skip_time_management_without_live_games():
    # Everything else is won, so the neutral 50 would rank among the weakest.
    games = [_daily_game(str(i), result="win", lost_on_time=i == 0) for i in range(3)]
    tips = analyze(games)["tips"]
    assert {"time_management", "flagging"}.isdisjoint(t["key"] for t in tips)
    assert len(tips) >= 3


def test_time_tips_do_not_mention_daily_games():
    games = [game("a", "loss", lost_on_time=True, moves=_clocked_moves([100, 3]))]
    out = analyze(games)
    tips = enrich_tips(out["tips"], out["skills"], out["overall"], build_details(games, {}))
    steps = next(t for t in tips if t["key"] == "flagging")["steps"]
    assert any("pre-move" in s for s in steps)
    assert not any("daily" in s for s in steps)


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


# --- Advice wording matches the data ---------------------------------------

def _eval_with_losses(uuid, losses, endgame_entry_ply=None, cpl=40.0):
    """Build a GameEval whose White moves drop by the given centipawn amounts.
    `losses` is a list of (ply_index, loss_cp) for even plies (White moves)."""
    max_ply = max(p for p, _ in losses) + 2
    curve = [0] * (max_ply + 1)
    loss_map = dict(losses)
    cur = 0
    for i in range(max_ply):
        if i in loss_map:
            cur -= loss_map[i]
        curve[i + 1] = cur
    return GameEval(uuid=uuid, user_color="white", user_cpl=cpl,
                    user_eval_curve=curve, endgame_entry_ply=endgame_entry_ply)


def test_opening_tip_does_not_blame_opening_when_line_has_no_evals():
    games = [game("it", "win", opening="Italian Game"),
             game("sc", "loss", opening="Sicilian Defense")]
    # Only the Sicilian game was analysed; Italian has no eval at all.
    evals = {"sc": _eval_with_losses("sc", [(2, 300)])}
    tips = openings_detail(games, evals)["specific_tips"]
    assert len(tips) == 1
    assert "hinge on the opening" not in tips[0]["text"]
    assert "mistakes happen" not in tips[0]["text"]


def test_opening_tip_says_the_centipawn_loss_is_for_whole_games():
    games = [game("g1", "win", opening="Italian Game", plies=40)]
    tip = openings_detail(games, {"g1": _eval_with_losses("g1", [(2, 300)])})["specific_tips"][0]
    assert "(avg centipawn loss 40.0 across these games)" in tip["text"]


def test_opening_tip_does_not_call_a_big_lead_roughly_level():
    games = [game("g1", "win", opening="Italian Game", plies=40)]
    ev = _eval_with_losses("g1", [(22, 250)], endgame_entry_ply=35)
    ev.move15_eval = 290
    tips = openings_detail(games, {"g1": ev})["specific_tips"]
    assert len(tips) == 1
    text = tips[0]["text"]
    assert "roughly level" not in text.lower()
    assert "+2.9" in text


def test_tactics_panel_and_tip_agree_on_worst_phase():
    # Opening: 3 mistakes (sum=3, weighted=3). Middlegame: 2 blunders (sum=2, weighted=4).
    losses = [(0, 120), (2, 120), (4, 120),   # opening: 3 mistakes
              (22, 250), (24, 250),           # middlegame: 2 blunders
              (40, 0)]                        # stretch game length to ~42 plies
    ev = _eval_with_losses("g1", losses, endgame_entry_ply=40)
    ev.user_blunders = 2
    ev.user_mistakes = 3
    games = [game("g1", "loss")]
    evals = {"g1": ev}
    details = build_details(games, evals)
    panel_text = " ".join(i["text"] for i in details["tactics"]["interpretation"])
    tips = [{"key": "tactics", "skill": "Tactics", "score": 20.0, "text": ""}]
    skills = [{"key": "tactics", "label": "Tactics", "score": 20.0, "stats": {}}]
    enriched = enrich_tips(tips, skills, {}, details)
    tip_text = " ".join(enriched[0]["rationale"])
    assert "middlegame" in panel_text
    assert "middlegame" in tip_text


def test_tip_tactics_does_not_claim_lowest_when_another_skill_is_lower():
    ev = _eval_with_losses("g1", [(22, 250)])
    ev.user_blunders = 1
    ev.user_mistakes = 0
    details = build_details([game("g1", "loss")], {"g1": ev})
    skills = [
        {"key": "openings", "label": "Openings", "score": 10.0, "stats": {}},
        {"key": "tactics", "label": "Tactics", "score": 40.0, "stats": {}},
    ]
    tips = [{"key": "tactics", "skill": "Tactics", "score": 40.0, "text": ""}]
    rationale = " ".join(enrich_tips(tips, skills, {}, details)[0]["rationale"])
    assert "lowest skill" not in rationale.lower()

    # When Tactics truly IS the lowest skill, keep saying so.
    skills_lowest = [
        {"key": "openings", "label": "Openings", "score": 60.0, "stats": {}},
        {"key": "tactics", "label": "Tactics", "score": 40.0, "stats": {}},
    ]
    rationale_lowest = " ".join(enrich_tips(
        [{"key": "tactics", "skill": "Tactics", "score": 40.0, "text": ""}],
        skills_lowest, {}, details)[0]["rationale"])
    assert "Tactics is your lowest skill at 40.0/100." in rationale_lowest


def test_tips_do_not_say_only_100_percent():
    ev = _eval_with_losses("g1", [(22, 250)])
    ev.user_blunders = 1
    ev.user_mistakes = 0
    details = build_details([game("g1", "win")], {"g1": ev})
    details["advantage_capitalization"]["buckets"] = [
        {"label": "+1.5", "games": 4, "wins": 4, "pct": 100.0},
    ]
    skills = [{"key": "tactics", "label": "Tactics", "score": 30.0, "stats": {}},
              {"key": "advantage_capitalization", "label": "Advantage capitalization",
               "score": 90.0, "stats": {}}]
    t_tip = enrich_tips(
        [{"key": "tactics", "skill": "Tactics", "score": 30.0, "text": ""}],
        skills, {}, details)[0]
    a_tip = enrich_tips(
        [{"key": "advantage_capitalization", "skill": "Advantage", "score": 90.0, "text": ""}],
        skills, {}, details)[0]
    assert "converted only 100" not in " ".join(t_tip["rationale"])
    assert "win only 100" not in " ".join(a_tip["rationale"])
