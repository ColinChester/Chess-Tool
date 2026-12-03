"""Mistake classifier and coaching text. Engine lines are written by hand, so
these run without Stockfish."""
import re

import chess

from chessstats import motifs
from chessstats.engine import coach_note


def _board(*sans, fen=None):
    b = chess.Board(fen) if fen else chess.Board()
    for s in sans:
        b.push_san(s)
    return b


def _line(board, *sans):
    """SAN line -> Move list, played from `board`."""
    b = board.copy()
    out = []
    for s in sans:
        mv = b.parse_san(s)
        out.append(mv)
        b.push(mv)
    return out


def _after(board, san):
    b = board.copy()
    b.push_san(san)
    return b


def _diag(board, played_san, best=(), reply=(), loss=300, before=0, after=-300, **kw):
    played = board.parse_san(played_san)
    return motifs.diagnose_move(
        board, played, _line(board, *best), _line(_after(board, played_san), *reply),
        loss=loss, before_mover=before, after_mover=after, **kw)


def keys(findings):
    return [f["key"] for f in findings]


def test_small_losses_get_no_cause():
    b = _board("e4", "e5", "Nf3")
    assert _diag(b, "Nc6", best=["Nc6"], reply=["Bb5"], loss=40) == []


def test_moving_a_piece_where_it_can_be_taken():
    b = _board("e4", "e5", "Nf3")
    f = _diag(b, "Qg5", best=["Nc6"], reply=["Nxg5"], loss=900, after=-900)
    assert keys(f)[0] == "hung_piece"
    assert f[0]["facts"]["square"] == "g5"
    assert f[0]["facts"]["attacker_square"] == "f3"
    assert "queen on g5" in f[0]["what"] and "knight on f3" in f[0]["what"]
    assert f[0]["kind"] == "process"


def test_ignoring_a_threat_the_opponent_just_made():
    b = _board("e4", "Nf6", "e5")
    f = _diag(b, "d6", best=["Nd5"], reply=["exf6"])
    assert keys(f)[0] == "ignored_threat"
    assert f[0]["facts"]["threat_move"] == "e5"
    assert "e5" in f[0]["missed"]


def test_an_even_trade_is_not_a_hung_piece():
    b = _board("e4", "e5", "Nf3", "Nc6", "d4", "exd4", "Nxd4")
    f = _diag(b, "Nxd4", best=["Nf6"], reply=["Qxd4"], loss=150, before=0, after=-150)
    assert "hung_piece" not in keys(f)


def test_walking_into_mate():
    b = _board("f3", "e5")
    f = _diag(b, "g4", best=["e4"], reply=["Qh4#"], loss=1000, after=-1000, mate_after=-1)
    assert keys(f)[0] == "walked_into_mate"
    assert "Qh4#" in f[0]["missed"]


def test_missed_mate_leads_even_when_something_else_went_wrong():
    b = _board("e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6")
    f = _diag(b, "d3", best=["Qxf7#"], reply=["Nxh5"], loss=1000, before=1000,
              after=-600, mate_before=1)
    assert keys(f)[0] == "missed_mate"
    assert f[0]["missed"] == "It starts with Qxf7#."
    assert "threw_win" in keys(f)


def test_missed_a_free_piece():
    b = _board("e4", "e5", "Nf3", "Qg5")
    f = _diag(b, "a3", best=["Nxg5"], reply=["Qxg2"], loss=900, before=900, after=0)
    assert "missed_free_piece" in keys(f)
    hit = next(x for x in f if x["key"] == "missed_free_piece")
    assert hit["facts"] == {"move": "Nxg5", "piece": "queen", "square": "g5"}


def test_allowing_a_knight_fork():
    b = _board(fen="r7/5k2/8/1N6/8/8/8/4K3 b - - 0 1")
    f = _diag(b, "Ke8", best=["Kf6"], reply=["Nc7+", "Kd7", "Nxa8"], loss=500,
              before=500, after=0)
    assert keys(f)[0] == "allowed_fork"
    assert sorted(f[0]["facts"]["targets"]) == ["a8", "e8"]
    assert "Nc7+" in f[0]["what"]


def test_clock_trouble_is_tagged():
    b = _board("e4", "e5", "Nf3")
    f = _diag(b, "Qg5", best=["Nc6"], reply=["Nxg5"], loss=900, after=-900, clock=4, base=180)
    assert "clock_panic" in keys(f)


def test_opponent_moves_are_described_by_side_name():
    b = _board("e4", "e5", "Nf3")
    f = _diag(b, "Qg5", best=["Nc6"], reply=["Nxg5"], loss=900, after=-900, you=False)
    assert "Black's queen on g5" in f[0]["what"] and "White's knight" in f[0]["what"]


def test_opening_habits():
    early = ["e4", "e5", "Qh5", "Nc6", "Bc4", "Nf6", "Qxf7#"]
    assert motifs.opening_habits(early, user_white=True) == ["early_queen"]
    assert motifs.opening_habits(early, user_white=False) == []
    # 20 moves each, nobody castles.
    shuffle = ["Nf3", "Nf6", "Ng1", "Ng8"] * 10
    assert "late_castle" in motifs.opening_habits(shuffle, user_white=True)


def test_summarize_causes_ranks_by_count():
    rows = motifs.summarize_causes([{"hung_piece": 2}, {"hung_piece": 1, "missed_mate": 1}, {}])
    assert [r["key"] for r in rows] == ["hung_piece", "missed_mate"]
    assert rows[0]["per_game"] == 1.0 and rows[0]["games"] == 3


def test_plain_language_swing():
    assert motifs.swing_words(400, 0) == "You went from winning to about equal."
    assert motifs.swing_words(-150, -250, "White") == "White stayed worse, but lost some ground."


def test_coach_note_names_only_verified_squares_and_hides_evals_for_beginners():
    b = _board("e4", "e5", "Nf3")
    f = _diag(b, "Qg5", best=["Nc6"], reply=["Nxg5"], loss=900, after=-900)
    note = coach_note("Blunder", 0, -900, "Qg5", "Nc6", f, reply_san="Nxg5", beginner=True)
    assert note["cause"] == "hung_piece"
    assert note["evals"] is None and "+0.0" not in note["text"]
    assert note["ask"].startswith("Before you let go of a piece")
    squares = set(re.findall(r"\b[a-h][1-8]\b", note["what"]))
    assert squares <= {"g5", "f3"}
    adv = coach_note("Blunder", 0, -900, "Qg5", "Nc6", f, reply_san="Nxg5", beginner=False)
    assert "Evaluation +0.0 to -9.0" in adv["text"]


def test_coach_note_falls_back_to_engine_moves_without_a_cause():
    note = coach_note("Mistake", 50, -120, "h3", "d4", [], reply_san="Ng5")
    assert note["what"] == "It allows Ng5."
    assert note["missed"] == "A better move was d4."
    assert note["cause"] is None
    assert coach_note("Good", 0, -10, "h3", "d4", []) is None


def test_tactics_panel_reports_most_common_mistake():
    from conftest import raw_game
    from chessstats.details import tactics_detail
    from chessstats.engine import GameEval
    from chessstats.pgn import parse_game

    g = parse_game(raw_game(), "bob")
    ev = GameEval(uuid=g.uuid, user_color="black", user_eval_curve=[0, 0, 0],
                  user_causes={"hung_piece": 3, "early_queen": 1, "allowed_fork": 1})
    d = tactics_detail([g], {g.uuid: ev})
    assert d["causes"][0]["key"] == "hung_piece"
    titles = [i["title"] for i in d["interpretation"]]
    assert "Your most common mistake" in titles
    assert d["how_to_improve"][0].startswith("Your habit to build: Before you let go")
