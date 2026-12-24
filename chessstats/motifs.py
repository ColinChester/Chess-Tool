"""Name *why* a move went wrong, in words a beginner can act on.

The engine tells us how much a move cost; this module tells us what kind of
mistake it was: a piece left hanging, a threat ignored, a fork allowed, a free
piece or a mate missed. Every finding is checked on the board with python-chess
and corroborated by the engine's lines, and the sentences we write only ever
mention pieces and squares recorded in the finding's `facts`. If nothing can be
verified we say less rather than something wrong.

Findings are plain dicts so they serialize straight into JSON and the engine
cache:

    {"key": "hung_piece", "label": "Hung a piece", "kind": "process",
     "facts": {...}, "what": "...", "missed": "...", "ask": "..."}

`kind` is "process" for mistakes a thinking habit prevents (not checking what
can be captured, not asking what the opponent's move threatens) and "content"
for ones that need pattern knowledge (spotting a fork, finding a mate).
"""
from __future__ import annotations

from typing import Dict, List, Optional

import chess

VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5,
         chess.QUEEN: 9, chess.KING: 100}
NAME = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
        chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}
SIDE = {chess.WHITE: "White", chess.BLACK: "Black"}

# Severity threshold (centipawns) for a move to get a named cause at all.
MISTAKE_CP = 100

# Display metadata per cause, in priority order: when a move has several
# causes, the first in this list is the one we lead with.
# These keys are saved in players' browsers and SQLite files, so don't rename or
# remove one: /api/progress/focus refuses keys it doesn't know.
CAUSES: Dict[str, Dict[str, str]] = {
    "walked_into_mate": {
        "label": "Walked into mate", "kind": "process",
        "ask": "Before you move, look at every check your opponent could give next."},
    "missed_mate": {
        "label": "Missed checkmate", "kind": "content",
        "ask": "When the enemy king is exposed, look at every check before anything else."},
    "hung_piece": {
        "label": "Hung a piece", "kind": "process",
        "ask": "Before you let go of a piece, ask: can it be taken, and is it defended?"},
    "ignored_threat": {
        "label": "Ignored a threat", "kind": "process",
        "ask": "After every move your opponent makes, ask: what does that move attack?"},
    "allowed_fork": {
        "label": "Allowed a fork", "kind": "content",
        "ask": "Before you move, look for a square where one enemy piece could attack two of yours."},
    "missed_free_piece": {
        "label": "Missed a free piece", "kind": "process",
        "ask": "Every move, start by looking at captures: is any enemy piece undefended?"},
    "missed_fork": {
        "label": "Missed a fork", "kind": "content",
        "ask": "Look for a move that attacks two things at once, especially with a knight or queen."},
    "allowed_tactic": {
        "label": "Allowed a tactic", "kind": "content",
        "ask": "Before you move, check every capture and check your opponent has in reply."},
    "threw_win": {
        "label": "Let a win slip", "kind": "content",
        "ask": "When you're winning, slow down, trade pieces, and check their threats first."},
    "clock_panic": {
        "label": "Clock trouble", "kind": "process",
        "ask": "Move a little faster early on so you still have time when it matters."},
    "early_queen": {
        "label": "Queen out early", "kind": "process",
        "ask": "In the first moves, develop knights and bishops before the queen."},
    "late_castle": {
        "label": "Castled late", "kind": "process",
        "ask": "Aim to castle within your first 10 moves."},
}
PRIORITY = list(CAUSES)


# --------------------------------------------------------------------------
# Board helpers
# --------------------------------------------------------------------------

def _value(board: chess.Board, sq: int) -> int:
    p = board.piece_at(sq)
    return VALUE[p.piece_type] if p else 0


def is_hanging(board: chess.Board, sq: int) -> bool:
    """True when the piece on `sq` can be won: attacked and undefended, or
    attacked by something cheaper than itself. Kings are never 'hanging'."""
    piece = board.piece_at(sq)
    if piece is None or piece.piece_type == chess.KING:
        return False
    attackers = board.attackers(not piece.color, sq)
    if not attackers:
        return False
    if not board.attackers(piece.color, sq):
        return True
    cheapest = min(_value(board, a) for a in attackers)
    return cheapest < VALUE[piece.piece_type]


def fork_targets(board: chess.Board, sq: int) -> List[int]:
    """Squares of enemy pieces that the piece on `sq` attacks and could win:
    the king, anything worth more than the attacker, or anything undefended.
    Two or more of these means a fork."""
    piece = board.piece_at(sq)
    if piece is None:
        return []
    out = []
    for t in board.attacks(sq):
        victim = board.piece_at(t)
        if victim is None or victim.color == piece.color:
            continue
        if victim.piece_type == chess.PAWN:
            continue
        if (victim.piece_type == chess.KING
                or VALUE[victim.piece_type] > VALUE[piece.piece_type]
                or not board.attackers(victim.color, t)):
            out.append(t)
    return out


def _material(board: chess.Board, color: bool) -> int:
    total = 0
    for p in board.piece_map().values():
        if p.piece_type == chess.KING:
            continue
        total += VALUE[p.piece_type] if p.color == color else -VALUE[p.piece_type]
    return total


def line_swing(board: chess.Board, line: List[chess.Move]) -> int:
    """Material the side to move at `board` nets by playing out `line`."""
    mover = board.turn
    before = _material(board, mover)
    b = board.copy(stack=False)
    for mv in line:
        if mv not in b.legal_moves:
            break
        b.push(mv)
    return _material(b, mover) - before


def _captured_on(board: chess.Board, line: List[chess.Move], sq: int, by: bool,
                 max_plies: int = 5) -> bool:
    """Does side `by` capture on `sq` within the first plies of `line`, before
    the piece standing there moves away?"""
    b = board.copy(stack=False)
    for mv in line[:max_plies]:
        if mv not in b.legal_moves:
            return False
        if b.turn == by and mv.to_square == sq and b.is_capture(mv):
            return True
        if b.turn != by and mv.from_square == sq:
            return False          # the piece stepped away
        b.push(mv)
    return False


def _san(board: chess.Board, mv: Optional[chess.Move]) -> Optional[str]:
    if mv is None or mv not in board.legal_moves:
        return None
    try:
        return board.san(mv)
    except Exception:
        return None


# --------------------------------------------------------------------------
# Wording
# --------------------------------------------------------------------------

class _Voice:
    """Second person for the player's own moves, side names otherwise."""

    def __init__(self, mover: bool, you: bool):
        self.mover, self.you = mover, you

    def own(self, ptype: int, sq: int) -> str:
        who = "your" if self.you else f"{SIDE[self.mover]}'s"
        return f"{who} {NAME[ptype]} on {chess.square_name(sq)}"

    def their(self, ptype: int, sq: int) -> str:
        who = "your opponent's" if self.you else f"{SIDE[not self.mover]}'s"
        return f"{who} {NAME[ptype]} on {chess.square_name(sq)}"

    @property
    def opp(self) -> str:
        return "your opponent" if self.you else SIDE[not self.mover]

    @property
    def Opp(self) -> str:
        o = self.opp
        return o[0].upper() + o[1:]


def _join(names: List[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _finding(key: str, facts: dict, what: str, missed: Optional[str] = None) -> dict:
    meta = CAUSES[key]
    return {"key": key, "label": meta["label"], "kind": meta["kind"],
            "facts": facts, "what": what, "missed": missed, "ask": meta["ask"]}


# --------------------------------------------------------------------------
# Per-move diagnosis
# --------------------------------------------------------------------------

def diagnose_move(
    board: chess.Board,
    played: chess.Move,
    best_line: List[chess.Move],
    reply_line: List[chess.Move],
    *,
    loss: int,
    before_mover: int,
    after_mover: int,
    mate_before: Optional[int] = None,
    mate_after: Optional[int] = None,
    clock: Optional[float] = None,
    base: Optional[int] = None,
    you: bool = True,
) -> List[dict]:
    """Name the causes of a costly move, most important first.

    `board` is the position before `played` (keep its move stack when possible:
    it lets us tell a threat the opponent just made from an older one).
    `best_line` is the engine's line from `board`, `reply_line` the engine's
    line after `played`. Evals and mate distances are from the mover's side;
    a negative `mate_after` means the opponent now has a forced mate.
    Returns [] for moves that cost less than a mistake.
    """
    if loss < MISTAKE_CP or played not in board.legal_moves:
        return []
    mover = board.turn
    v = _Voice(mover, you)
    after = board.copy()
    after.push(played)
    findings: List[dict] = []

    # 1. Walked into a forced mate.
    if mate_after is not None and mate_after < 0:
        reply_san = _san(after, reply_line[0]) if reply_line else None
        facts = {"mate_in": abs(mate_after), "reply": reply_san}
        what = f"This allows a forced checkmate in {abs(mate_after)}."
        missed = (f"{v.Opp} starts it with {reply_san}." if reply_san else None)
        findings.append(_finding("walked_into_mate", facts, what, missed))

    # 2. Material left en prise, confirmed by the engine's reply line.
    reply_swing = line_swing(after, reply_line)
    hung = None
    if not findings:
        candidates = []
        for sq, p in after.piece_map().items():
            if p.color != mover or p.piece_type in (chess.KING, chess.PAWN):
                continue
            if is_hanging(after, sq) and _captured_on(after, reply_line, sq, not mover):
                candidates.append(sq)
        # A capture that gets recaptured for equal value is a trade, not a hang.
        if played.to_square in candidates and board.is_capture(played):
            gained = _value(board, played.to_square) if not board.is_en_passant(played) else 1
            if gained >= _value(after, played.to_square):
                candidates.remove(played.to_square)
        if candidates and reply_swing >= 1:
            hung = max(candidates, key=lambda s: _value(after, s))

    if hung is not None:
        ptype = after.piece_at(hung).piece_type
        attackers = after.attackers(not mover, hung)
        a_sq = min(attackers, key=lambda s: _value(after, s))
        a_type = after.piece_at(a_sq).piece_type
        facts = {"square": chess.square_name(hung), "piece": NAME[ptype],
                 "attacker": NAME[a_type], "attacker_square": chess.square_name(a_sq),
                 "defended": bool(after.attackers(mover, hung))}
        attacker_txt = v.their(a_type, a_sq)
        if hung == played.to_square:
            if board.is_capture(played) and not board.is_en_passant(played):
                got = board.piece_at(played.to_square)
                tail = f", and the {NAME[got.piece_type]} it took is worth less."
            elif board.is_en_passant(played):
                tail = ", and the pawn it took is worth less."
            else:
                tail = " for free." if not facts["defended"] else ", and it's worth more."
            what = f"This puts {v.own(ptype, hung)} where {attacker_txt} can take it" + tail
            findings.append(_finding("hung_piece", facts, what))
        else:
            already = is_hanging(board, hung) and board.piece_at(hung) == after.piece_at(hung)
            if already:
                fresh = False
                last_san = None
                if board.move_stack:
                    prev = board.copy()
                    last = prev.pop()
                    last_san = _san(prev, last)
                    fresh = not is_hanging(prev, hung)
                facts["threat_move"] = last_san if fresh else None
                what = f"{v.own(ptype, hung)[0].upper()}{v.own(ptype, hung)[1:]} was under attack, and this move doesn't save it."
                missed = (f"{v.Opp}'s last move, {last_san}, attacked it."
                          if fresh and last_san else
                          f"{attacker_txt[0].upper()}{attacker_txt[1:]} was already attacking it.")
                findings.append(_finding("ignored_threat", facts, what, missed))
            else:
                what = (f"This leaves {v.own(ptype, hung)} without enough protection, "
                        f"and {attacker_txt} can take it.")
                findings.append(_finding("hung_piece", facts, what))

    # 3. A fork as the opponent's reply.
    if not findings and reply_line and reply_line[0] in after.legal_moves and reply_swing >= 2:
        r = reply_line[0]
        reply_san = _san(after, r)
        b2 = after.copy(stack=False)
        b2.push(r)
        targets = fork_targets(b2, r.to_square)
        if len(targets) >= 2:
            fp = b2.piece_at(r.to_square).piece_type
            names = [v.own(b2.piece_at(t).piece_type, t) for t in targets]
            facts = {"move": reply_san, "piece": NAME[fp], "square": chess.square_name(r.to_square),
                     "targets": [chess.square_name(t) for t in targets]}
            what = (f"This allows {reply_san}, a fork: {v.their(fp, r.to_square)} "
                    f"attacks {_join(names)} at once.")
            findings.append(_finding("allowed_fork", facts, what))

    # 4. What the mover could have done instead.
    best = best_line[0] if best_line and best_line[0] in board.legal_moves else None
    best_san = _san(board, best)
    if best is not None and best != played:
        if mate_before is not None and mate_before > 0 and not (mate_after is not None and mate_after > 0):
            facts = {"move": best_san, "mate_in": mate_before}
            findings.append(_finding(
                "missed_mate", facts,
                f"There was a forced checkmate in {mate_before}.",
                f"It starts with {best_san}."))
        else:
            best_swing = line_swing(board, best_line)
            if (board.is_capture(best) and not board.is_en_passant(best)
                    and _value(board, best.to_square) >= 3
                    and is_hanging(board, best.to_square)
                    and best_swing >= _value(board, best.to_square) - 1):
                vt = board.piece_at(best.to_square).piece_type
                facts = {"move": best_san, "piece": NAME[vt],
                         "square": chess.square_name(best.to_square)}
                findings.append(_finding(
                    "missed_free_piece", facts,
                    f"{v.their(vt, best.to_square)[0].upper()}{v.their(vt, best.to_square)[1:]} could be won.",
                    f"{best_san} wins it."))
            elif best_swing >= 2:
                b3 = board.copy(stack=False)
                b3.push(best)
                targets = fork_targets(b3, best.to_square)
                if len(targets) >= 2:
                    fp = b3.piece_at(best.to_square).piece_type
                    names = [v.their(b3.piece_at(t).piece_type, t) for t in targets]
                    facts = {"move": best_san, "piece": NAME[fp],
                             "square": chess.square_name(best.to_square),
                             "targets": [chess.square_name(t) for t in targets]}
                    findings.append(_finding(
                        "missed_fork", facts,
                        "There was a fork available.",
                        f"{best_san} attacks {_join(names)} at once."))

    # 5. Generic material loss the engine sees, if nothing more specific fired.
    if not any(f["key"] in ("walked_into_mate", "hung_piece", "ignored_threat", "allowed_fork")
               for f in findings) and reply_line and reply_swing >= 1:
        b = after.copy(stack=False)
        cap = None
        for mv in reply_line:
            if mv not in b.legal_moves:
                break
            if b.turn != mover and b.is_capture(mv):
                victim = b.piece_at(mv.to_square)
                cap = (_san(b, mv), NAME[victim.piece_type] if victim else "pawn")
                break
            b.push(mv)
        if cap and reply_swing <= loss / 100 * 1.5 + 1:
            first = _san(after, reply_line[0])
            facts = {"move": first, "capture": cap[0], "piece": cap[1], "points": reply_swing}
            unit = "point" if reply_swing == 1 else "points"
            if cap[0] == first:
                what = f"This lets {v.opp} win material with {first} (about {reply_swing} {unit})."
            else:
                what = (f"After {first}, {v.opp} wins material "
                        f"(about {reply_swing} {unit}, starting with {cap[0]}).")
            findings.append(_finding("allowed_tactic", facts, what))

    # 6. Context tags.
    if before_mover >= 200 and after_mover < 100:
        findings.append(_finding(
            "threw_win", {"before": before_mover, "after": after_mover},
            "You were winning before this move." if you else f"{SIDE[mover]} was winning before this move."))
    if clock is not None and base:
        low = max(base * 0.10, 10)
        if clock < low:
            findings.append(_finding(
                "clock_panic", {"clock": round(clock, 1)},
                f"This was played with {clock:.0f} seconds left on the clock."))

    findings.sort(key=lambda f: PRIORITY.index(f["key"]))
    return findings


# --------------------------------------------------------------------------
# Whole-game opening habits
# --------------------------------------------------------------------------

def opening_habits(sans: List[str], user_white: bool) -> List[str]:
    """Opening-habit causes for one game: queen out in the first 5 moves, or
    no castling within the first 10 moves of a game that lasted 20+ moves."""
    board = chess.Board()
    color = chess.WHITE if user_white else chess.BLACK
    user_moves = 0
    early_queen = False
    castled_by = None
    for san in sans:
        try:
            mv = board.parse_san(san)
        except Exception:
            break
        if board.turn == color:
            user_moves += 1
            piece = board.piece_at(mv.from_square)
            if user_moves <= 5 and piece and piece.piece_type == chess.QUEEN:
                early_queen = True
            if board.is_castling(mv) and castled_by is None:
                castled_by = user_moves
        board.push(mv)
    out = []
    if early_queen:
        out.append("early_queen")
    if user_moves >= 20 and (castled_by is None or castled_by > 10):
        out.append("late_castle")
    return out


# --------------------------------------------------------------------------
# Plain-language evaluation
# --------------------------------------------------------------------------

def standing(cp: int) -> str:
    """Describe a mover-POV evaluation in words."""
    if cp >= 300:
        return "winning"
    if cp >= 100:
        return "better"
    if cp > -100:
        return "about equal"
    if cp > -300:
        return "worse"
    return "losing"


def swing_words(before_mover: int, after_mover: int, subject: str = "You") -> str:
    """'You went from winning to about equal.' Evals are from the mover's side."""
    a, b = standing(before_mover), standing(after_mover)
    subj = subject
    if a == b:
        return f"{subj} stayed {b}, but lost some ground." if before_mover > after_mover else f"{subj} stayed {b}."
    return f"{subj} went from {a} to {b}."


# --------------------------------------------------------------------------
# Aggregation across games
# --------------------------------------------------------------------------

def summarize_causes(per_game: List[Dict[str, int]]) -> List[dict]:
    """Turn per-game cause counts into a ranked list with rates per game.
    Opening habits count games affected; move causes count mistakes."""
    n = len(per_game)
    if not n:
        return []
    totals: Dict[str, int] = {}
    for counts in per_game:
        for k, c in (counts or {}).items():
            if k in CAUSES:
                totals[k] = totals.get(k, 0) + c
    rows = []
    for k, c in totals.items():
        meta = CAUSES[k]
        rows.append({"key": k, "label": meta["label"], "kind": meta["kind"],
                     "ask": meta["ask"], "count": c, "games": n,
                     "per_game": round(c / n, 2)})
    rows.sort(key=lambda r: (-r["count"], PRIORITY.index(r["key"])))
    return rows
