"""The per-game engine cache must be keyed on whose side is analysed.

A chess.com game has one uuid but two players. The cached GameEval holds
user-side numbers (user_cpl, user_blunders, the user's eval curve, ...), so
analysing the same game for the opponent must not return the first player's
results."""
import chess
import pytest

import chessstats.engine as engine_mod
from chessstats.engine import EngineAnalyzer, GameEval
from chessstats.pgn import parse_game
from conftest import raw_game


@pytest.fixture
def analyzer(monkeypatch, tmp_path):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path)
    a = object.__new__(EngineAnalyzer)  # no Stockfish binary needed
    a.depth, a.max_games = 12, 30
    return a


def both_sides():
    g = raw_game()
    return parse_game(g, "alice"), parse_game(g, "bob")


def test_same_game_different_player_gets_its_own_cache_entry(analyzer):
    white, black = both_sides()
    assert white.uuid == black.uuid
    assert white.user_color == chess.WHITE and black.user_color == chess.BLACK
    assert analyzer._cache_path(white) != analyzer._cache_path(black)


def test_same_player_still_hits_the_cache(analyzer):
    first, _ = both_sides()
    again, _ = both_sides()
    assert analyzer._cache_path(first) == analyzer._cache_path(again)


def test_analyze_does_not_return_the_opponents_cached_eval(analyzer, monkeypatch):
    white, black = both_sides()
    evaluated = []

    def fake_eval(engine, g):
        evaluated.append(g.user_color)
        return GameEval(uuid=g.uuid,
                        user_color="white" if g.user_color == chess.WHITE else "black")

    class FakeEngine:
        def quit(self):
            pass

    monkeypatch.setattr(analyzer, "_eval_game", fake_eval)
    monkeypatch.setattr(analyzer, "_open", lambda **k: FakeEngine())

    assert analyzer.analyze([white])[white.uuid].user_color == "white"
    assert analyzer.analyze([black])[black.uuid].user_color == "black"
    assert evaluated == [chess.WHITE, chess.BLACK]

    # Both sides are cached now, so neither is evaluated again.
    assert analyzer.analyze([white])[white.uuid].user_color == "white"
    assert analyzer.analyze([black])[black.uuid].user_color == "black"
    assert evaluated == [chess.WHITE, chess.BLACK]
