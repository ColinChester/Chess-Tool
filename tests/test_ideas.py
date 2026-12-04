"""Why a move works: tactics, threats and the engine line that follows.
Engine lines are written by hand, so these run without Stockfish."""
import re

import chess

from chessstats import ideas, motifs
from chessstats.engine import ERROR_CLASSES, coach_note, praise_note

W, B = chess.WHITE, chess.BLACK


def _board(*sans, fen=None):
    b = chess.Board(fen) if fen else chess.Board()
    for s in sans:
        b.push_san(s)
    return b


def _line(board, *sans):
    b = board.copy()
    out = []
    for s in sans:
        mv = b.parse_san(s)
        out.append(mv)
        b.push(mv)
    return out


def _ex(board, san, *follow, pov=W, **kw):
    mv = board.parse_san(san)
    after = board.copy()
    after.push(mv)
    return ideas.explain(board, mv, _line(after, *follow), pov=pov, **kw)


def keys(ex):
    return [i["key"] for i in ex["ideas"]]


def test_fork_names_both_targets():
    b = _board(fen="r3k3/8/8/8/8/2N5/8/4K3 w - - 0 1")
    ex = _ex(b, "Nd5")                      # attacks nothing yet
    assert "fork" not in keys(ex)
    b = _board(fen="r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1")
    ex = _ex(b, "Nc7+", "Kd7", "Nxa8", eval_cp=500)
    assert keys(ex)[0] == "fork"
    assert "king on e8" in ex["because"] and "rook on a8" in ex["because"]
    assert ex["line"] == "1.Nc7+ Kd7 2.Nxa8"
    assert "5 points" in ex["outcome"] and "rook" in ex["outcome"]


def test_skewer_and_pin():
    ex = _ex(_board(fen="4k2r/8/8/8/8/8/8/R3K3 w - - 0 1"), "Ra8+")
    assert "skewer" in keys(ex)
    assert "king on e8" in ex["because"] and "rook on h8" in ex["because"]
    ex = _ex(_board(fen="5k2/8/3q4/8/8/8/3B4/4K3 w - - 0 1"), "Bb4")
    assert "pin" in keys(ex)
    assert "queen on d6 against the king" in ex["because"]


def test_free_capture_and_recapture():
    ex = _ex(_board(fen="4k3/8/8/8/8/8/4q3/R3K3 w - - 0 1"), "Kxe2")
    assert keys(ex)[0] == "wins_material"
    assert "queen on e2 for free" in ex["because"]
    ex = _ex(_board("e4", "d5", "exd5"), "Qxd5", pov=B)
    assert keys(ex) == ["recapture"]
    assert ex["because"] == "Qxd5 takes back on d5, restoring the material balance."
    # Taking a queen that just grabbed a pawn is winning material, not a recapture.
    b = _board(fen="4k3/8/8/8/8/8/5Pq1/4KQ2 w - - 0 1")
    b.push_san("Kd1")
    b.push_san("Qxf2")
    assert keys(_ex(b, "Qxf2"))[0] == "wins_material"


def test_threats_made_and_stopped():
    # Bc4 lines up a mate on f7 with the queen.
    b = _board("e4", "e5", "Qh5", "Nc6")
    ex = _ex(b, "Bc4")
    assert "mate_threat" in keys(ex) and "Qxf7#" in ex["because"]
    # ...and g6 stops it while hitting the queen.
    b = _board("e4", "e5", "Qh5", "Nc6", "Bc4")
    ex = _ex(b, "g6", pov=B)
    assert {"stops_mate", "threat"} <= set(keys(ex))
    assert "Qxf7#" in ex["because"]
    assert "your opponent's queen on h5" in ex["because"]


def test_saving_an_attacked_piece():
    b = _board("e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6", "Ng5", "d5", "exd5", "Na5")
    ex = _ex(b, "Bb5+")
    assert "saves_piece" in keys(ex) and "check" in keys(ex)
    assert "bishop on c4 out of danger" in ex["because"]


def test_quiet_and_opening_ideas():
    assert keys(_ex(_board(fen="4k3/8/8/8/8/8/8/R3K2R w KQ - 0 1"), "O-O")) == ["castles"]
    assert "develops" in keys(_ex(_board("e4", "e5"), "Nf3"))
    assert keys(_ex(_board(), "e4")) == ["centre"]
    assert keys(_ex(_board(fen="4k3/8/8/3P4/8/8/8/4K3 w - - 0 1"), "d6")) == ["passed_pawn"]
    assert keys(_ex(_board("e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6"), "Qxf7#")) == ["checkmate"]


def test_sacrifice_and_brilliant():
    # Fried Liver: Nxf7 gives the knight for a pawn but forks queen and rook.
    b = _board("e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6", "Ng5", "d5", "exd5", "Nxd5")
    ex = _ex(b, "Nxf7", "Kxf7", "Qf3+", "Ke6")
    assert keys(ex)[:2] == ["sacrifice", "fork"]
    assert ideas.is_brilliant(ex, loss=0, before_mover=50, after_mover=60)
    assert not ideas.is_brilliant(ex, loss=80, before_mover=50, after_mover=-30)
    assert not ideas.is_brilliant(ex, loss=0, before_mover=900, after_mover=900)


def test_material_claim_needs_the_evaluation_to_agree():
    b = _board(fen="r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1")
    assert _ex(b, "Nc7+", "Kd7", "Nxa8", eval_cp=500)["outcome"]
    # The line wins a rook on paper but the engine says it's level: the line
    # probably stops mid-exchange, so we don't claim it.
    assert _ex(b, "Nc7+", "Kd7", "Nxa8", eval_cp=0)["outcome"] is None


def test_side_names_without_a_player():
    b = _board(fen="r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1")
    ex = _ex(b, "Nc7+", "Kd7", "Nxa8", pov=None, eval_cp=500)
    assert "Black's king on e8" in ex["because"]
    assert ex["outcome"].startswith("White comes out")


def test_only_verified_squares_are_named():
    b = _board("e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6", "Ng5", "d5", "exd5", "Nxd5")
    ex = _ex(b, "Nxf7", "Kxf7", "Qf3+", "Ke6")
    squares = set(re.findall(r"\b[a-h][1-8]\b", ex["because"]))
    facts = set()
    for i in ex["ideas"]:
        for v in i["facts"].values():
            facts |= set(v) if isinstance(v, list) else {v}
    assert squares <= facts | {"f7"}


def test_coach_note_explains_why_the_reply_hurts_and_the_better_move():
    # 1.e4 e5 2.Nf3 Nc6 3.Bc4 Nf6 4.Ng5 d5 5.exd5 Nxd5?: allows Nxf7.
    before = _board("e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6", "Ng5", "d5", "exd5")
    played = before.parse_san("Nxd5")
    after = before.copy()
    after.push(played)
    reply = _line(after, "Nxf7", "Kxf7", "Qf3+", "Ke6")
    best = _line(before, "Na5")
    reply_ex = ideas.explain(after, reply[0], reply[1:], pov=B, eval_cp=150)
    best_ex = ideas.explain(before, best[0], [], pov=B, eval_cp=0)
    note = coach_note("Mistake", 0, -150, "Nxd5", "Na5", [], reply_san="Nxf7",
                      you=True, reply_ex=reply_ex, best_ex=best_ex)
    assert note["what"] == "It allows Nxf7."
    assert note["why"].startswith("Nxf7 offers your opponent's knight on f7 as a sacrifice")
    assert "forks your queen on d8 and your rook on h8" in note["why"]
    assert "The engine's line: 6.Nxf7 Kxf7 7.Qf3+ Ke6, and your opponent is 2 points down in material" in note["why"]
    assert note["better"] == ("Na5 attacks your opponent's bishop on c4, which has no defender. "
                              "It also moves your knight on c6 out of danger.")
    assert f"Why that hurts: {note['why']}" in note["text"]
    assert f"Why Na5 is better: {note['better']}" in note["text"]


def test_coach_note_shows_how_the_mate_goes():
    f = [{"key": "walked_into_mate", "label": "Walked into mate", "kind": "process",
          "facts": {}, "what": "This allows a forced checkmate in 1.", "missed": None,
          "ask": "Look at checks."}]
    reply_ex = _ex(_board("e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6"), "Qxf7#")
    note = coach_note("Blunder", 0, -1000, "Nf6", "g6", f, reply_ex=reply_ex)
    assert note["why"] is None            # a one-move line needs no "how it goes"
    mate = {"ideas": [], "outcome": "it ends in checkmate", "line": "3.Qh5+ g6 4.Qxg6#"}
    note = coach_note("Blunder", 0, -1000, "f6", "Nf6", f, reply_ex=mate)
    assert note["why"] == "How the mate goes: 3.Qh5+ g6 4.Qxg6#."
    assert note["missed"] == "A better move was Nf6."
    start = {"ideas": [], "outcome": None, "line": "17.Qd5+ Bd6 18.Bb5+"}
    note = coach_note("Blunder", 0, -1000, "f6", "Nf6", f, reply_ex=start)
    assert note["why"] == "How the mate starts: 17.Qd5+ Bd6 18.Bb5+."


def test_quiet_replies_are_not_explained_as_threats():
    quiet = {"ideas": [ideas._idea("develops", "develops the knight")], "attacking": False,
             "outcome": None, "line": "6...Nc6 7.O-O", "because": "Nc6 develops the knight."}
    assert coach_note("Inaccuracy", 0, -60, "h3", "d4", [], reply_ex=quiet)["why"] is None
    check_only = {"ideas": [ideas._idea("escapes_check", "gets out of check")],
                  "outcome": None, "line": "18.Ke1", "because": "Ke1 gets out of check."}
    assert coach_note("Mistake", 0, -150, "Kd1", "Ke1", [], best_ex=check_only)["better"] is None


def test_praise_note_for_good_moves():
    b = _board(fen="r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1")
    ex = _ex(b, "Nc7+", "Kd7", "Nxa8", eval_cp=500)
    p = praise_note("Best", 100, 500, "Nc7+", "Nc7+", ex)
    assert p["headline"] == "Nc7+ is the best move."
    assert p["why"].startswith("Nc7+ forks")
    assert p["line"].startswith("The engine's line: 1.Nc7+ Kd7 2.Nxa8, and you come out")
    assert p["labels"][0] == "Fork" and p["tactical"]
    assert p["alt"] is None
    p = praise_note("Good", 0, -10, "h3", "d4", None, mover_name="You", beginner=True)
    assert p["why"] == "It's a quiet move that keeps you about equal without giving anything away."
    assert p["alt"] == "The engine's top choice was d4." and p["evals"] is None
    assert praise_note("Brilliant", 0, 50, "Nxf7", "Nxf7", None)["headline"].endswith("a sacrifice that works.")
    for cls in ERROR_CLASSES:
        assert praise_note(cls, 0, -300, "h3", "d4", None) is None


def test_existing_cause_wording_is_untouched():
    # The good-move module leans on motifs' helpers; keep them consistent.
    assert motifs.fork_targets(_board(fen="r3k3/2N5/8/8/8/8/8/4K3 b - - 0 1"), chess.C7)


def test_recapture_line_is_not_reported_as_winning_a_piece():
    b = _board("e4", "e5", "Nf3", "d6", "d4", "Bg4", "dxe5", "Bxf3")
    ex = _ex(b, "Qxf3", "dxe5", eval_cp=150)
    assert keys(ex)[0] == "recapture"
    assert ex["outcome"] is None
