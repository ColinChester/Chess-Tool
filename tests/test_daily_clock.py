"""A daily game's clock runs for days, so the engine pass and the game review must
not blame mistakes in it on clock trouble. A scripted engine stands in for
Stockfish: it calls the game level until Black's 3...Nf6, a blunder."""
import json
from contextlib import contextmanager

import chess
import chess.engine
import pytest

from chessstats.engine import EngineAnalyzer
from chessstats.pgn import parse_game
from conftest import SCHOLARS_MATE_PGN, raw_game

NF6_PLY = 6


class ScriptedEngine:
    def analyse(self, board, limit):
        cp = 600 if board.ply() >= NF6_PLY else 0
        return {"score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE),
                "pv": [next(iter(board.legal_moves))]}


@pytest.fixture
def analyzer(monkeypatch):
    a = object.__new__(EngineAnalyzer)  # no Stockfish binary needed
    a.depth, a.max_games, a._chess_engine = 12, 30, chess.engine

    @contextmanager
    def shared():
        yield ScriptedEngine()

    monkeypatch.setattr(a, "_shared_engine", shared)
    return a


def live():
    """Black blunders with 4 seconds left of 3 minutes."""
    pgn = SCHOLARS_MATE_PGN.replace("0:02:40", "0:00:04")
    return parse_game(raw_game(pgn), "bob")


def daily():
    """Black blunders with an hour left of one day per move."""
    pgn = SCHOLARS_MATE_PGN.replace("0:02:40", "1:00:00")
    return parse_game(raw_game(pgn, time_class="daily", time_control="1/86400"), "bob")


@pytest.mark.parametrize("make,blamed", [(live, True), (daily, False)])
def test_engine_pass_blames_only_live_clocks(analyzer, make, blamed):
    ge = analyzer._eval_game(ScriptedEngine(), make())
    assert ge.user_blunders == 1
    assert ("clock_panic" in ge.user_causes) is blamed


@pytest.mark.parametrize("make,blamed", [(live, True), (daily, False)])
def test_game_review_blames_only_live_clocks(analyzer, make, blamed):
    review = json.dumps(analyzer.review_game(make()))
    assert ("clock_panic" in review) is blamed


def test_daily_games_do_not_reuse_results_cached_before_the_fix(analyzer):
    as_live, as_daily = live(), daily()
    assert as_live.uuid == as_daily.uuid
    assert analyzer._cache_key(as_live) != analyzer._cache_key(as_daily)
