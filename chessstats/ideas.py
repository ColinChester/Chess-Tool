"""Say *why* a move works: the tactic it plays, the threat it makes or stops,
and where the engine's line goes from there.

motifs.py names what went wrong with a costly move. This module looks at a
move from the other side and names what it achieves, so that

* a good move gets a real explanation ("Nd5 forks the queen on c7 and the rook
  on e7"), not just a label, and
* when a mistake "allows Nd5", we can also say why Nd5 hurts, and why the
  engine's better move would have worked.

As in motifs.py, every idea is checked on the board with python-chess and the
sentences only name pieces and squares that were verified there. Material
claims about the engine's line are only made when the evaluation backs them
up, because a short line can stop in the middle of an exchange.

Each idea is a plain dict:

    {"key": "fork", "label": "Fork", "text": "forks the king on g8 and ...",
     "facts": {...}}

`text` is a verb phrase meant to follow the move ("Nd5 forks ..."), so ideas
can be joined into one sentence.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import chess

from .motifs import NAME, SIDE, VALUE, _material as _material_for, fork_targets, is_hanging, line_swing

# Display labels, in the order ideas are reported when a move has several.
LABELS: Dict[str, str] = {
    "checkmate": "Checkmate",
    "forced_mate": "Forced mate",
    "sacrifice": "Sacrifice",
    "promotion": "Promotion",
    "double_check": "Double check",
    "fork": "Fork",
    "discovered_attack": "Discovered attack",
    "skewer": "Skewer",
    "pin": "Pin",
    "wins_material": "Wins material",
    "recapture": "Recaptures",
    "mate_threat": "Threatens mate",
    "stops_mate": "Stops a mate threat",
    "threat": "Creates a threat",
    "saves_piece": "Saves a piece",
    "check": "Check",
    "passed_pawn": "Passed pawn",
    "castles": "King safety",
    "develops": "Development",
    "centre": "Centre control",
    "trade": "Trade",
    "escapes_check": "Escapes check",
}
ORDER = list(LABELS)

# Ideas that describe a concrete tactic rather than general good play.
TACTICAL = {"checkmate", "forced_mate", "sacrifice", "promotion", "double_check",
            "fork", "discovered_attack", "skewer", "pin", "wins_material",
            "mate_threat", "stops_mate", "threat", "saves_piece"}

# Ideas that hurt the other side (as opposed to defending or developing):
# these are what make an opponent's reply worth explaining.
ATTACKING = {"checkmate", "forced_mate", "sacrifice", "promotion", "double_check",
             "fork", "discovered_attack", "skewer", "pin", "wins_material",
             "mate_threat", "threat"}

_ROOK_DIRS = [(1, 0), (-1, 0), (0, 1), (0, -1)]
_BISHOP_DIRS = [(1, 1), (1, -1), (-1, 1), (-1, -1)]


# --------------------------------------------------------------------------
# Wording
# --------------------------------------------------------------------------

class _Names:
    """Names pieces from the point of view of `pov` (the player reading the
    review): "your knight on f3" / "your opponent's queen on d8". With no pov
    we use side names: "White's knight on f3"."""

    def __init__(self, pov: Optional[bool]):
        self.pov = pov

    def owner(self, color: bool) -> str:
        if self.pov is None:
            return f"{SIDE[color]}'s"
        return "your" if color == self.pov else "your opponent's"

    def piece(self, board: chess.Board, sq: int) -> str:
        p = board.piece_at(sq)
        return f"{self.owner(p.color)} {NAME[p.piece_type]} on {chess.square_name(sq)}"

    def side(self, color: bool, cap: bool = False) -> str:
        if self.pov is None:
            return SIDE[color]
        s = "you" if color == self.pov else "your opponent"
        return s[0].upper() + s[1:] if cap else s

    def verb(self, color: bool, plural: str, singular: str) -> str:
        """Pick 'are'/'is' style agreement for side(color)."""
        return plural if (self.pov is not None and color == self.pov) else singular


def _join(items: List[str]) -> str:
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def _idea(key: str, text: str, **facts) -> dict:
    return {"key": key, "label": LABELS[key], "text": text, "facts": facts}


def _san(board: chess.Board, mv: chess.Move) -> Optional[str]:
    try:
        return board.san(mv)
    except Exception:
        return None


def format_line(board: chess.Board, line: List[chess.Move], max_plies: int = 6) -> Tuple[str, chess.Board]:
    """'13.Nxf7+ Kxf7 14.Qh5+' for the first plies of `line`, and the board at
    its end. Stops at the first illegal move."""
    b = board.copy(stack=False)
    parts: List[str] = []
    for i, mv in enumerate(line[:max_plies]):
        if mv not in b.legal_moves:
            break
        san = b.san(mv)
        if b.turn == chess.WHITE:
            parts.append(f"{b.fullmove_number}.{san}")
        elif i == 0:
            parts.append(f"{b.fullmove_number}...{san}")
        else:
            parts.append(san)
        b.push(mv)
    return " ".join(parts), b


# --------------------------------------------------------------------------
# Board helpers
# --------------------------------------------------------------------------

def _val(piece: Optional[chess.Piece]) -> int:
    return VALUE[piece.piece_type] if piece else 0


def _ray(board: chess.Board, sq: int, d: Tuple[int, int], n: int = 2) -> List[int]:
    """The first `n` occupied squares from `sq` in direction `d`."""
    f, r = chess.square_file(sq), chess.square_rank(sq)
    out: List[int] = []
    while len(out) < n:
        f, r = f + d[0], r + d[1]
        if not (0 <= f < 8 and 0 <= r < 8):
            break
        s = chess.square(f, r)
        if board.piece_at(s):
            out.append(s)
    return out


def _dirs(ptype: int) -> List[Tuple[int, int]]:
    if ptype == chess.ROOK:
        return _ROOK_DIRS
    if ptype == chess.BISHOP:
        return _BISHOP_DIRS
    if ptype == chess.QUEEN:
        return _ROOK_DIRS + _BISHOP_DIRS
    return []


def _mates_in_one(board: chess.Board) -> List[chess.Move]:
    out = []
    for mv in board.legal_moves:
        if not board.gives_check(mv):
            continue
        board.push(mv)
        if board.is_checkmate():
            out.append(mv)
        board.pop()
    return out


def _threatened_mates(board: chess.Board, by: bool) -> List[chess.Move]:
    """Mates in one that side `by` would have if it were its turn."""
    b = board.copy(stack=False)
    if b.turn != by:
        if b.is_check():
            return []
        b.push(chess.Move.null())
    return _mates_in_one(b)


def _recaptures(board: chess.Board, move: chess.Move) -> int:
    """If `move` takes back on the square where the opponent just captured,
    the value of what the opponent took there; else 0."""
    if not board.move_stack or not board.is_capture(move):
        return 0
    prev = board.copy()
    last = prev.pop()
    if last.to_square != move.to_square or not prev.is_capture(last):
        return 0
    return 1 if prev.is_en_passant(last) else _val(prev.piece_at(last.to_square))


def _baseline(board: chess.Board, first: Optional[chess.Move]) -> chess.Board:
    """Where to count material from: if the line starts by taking back on the
    square where the opponent just captured, count from before that capture,
    so a recapture isn't reported as winning a piece."""
    if board.move_stack and first is not None:
        prev = board.copy()
        last = prev.pop()
        if prev.is_capture(last) and last.to_square == first.to_square:
            return prev
    return board


def _is_passed(board: chess.Board, sq: int) -> bool:
    p = board.piece_at(sq)
    if p is None or p.piece_type != chess.PAWN:
        return False
    f, r = chess.square_file(sq), chess.square_rank(sq)
    step = 1 if p.color == chess.WHITE else -1
    for ff in (f - 1, f, f + 1):
        if not 0 <= ff < 8:
            continue
        rr = r + step
        while 0 <= rr < 8:
            q = board.piece_at(chess.square(ff, rr))
            if q and q.piece_type == chess.PAWN and q.color != p.color:
                return False
            rr += step
    return True


# --------------------------------------------------------------------------
# What a move does
# --------------------------------------------------------------------------

def move_ideas(board: chess.Board, move: chess.Move, *,
               pov: Optional[bool] = None,
               mate_in: Optional[int] = None) -> List[dict]:
    """The ideas behind `move` in `board`, most important first.

    `pov` is the colour of the player reading the review (pieces are named
    "your ..." for that side), or None for side names. `mate_in` is a known
    forced mate for the mover after this move, from the engine."""
    if move not in board.legal_moves:
        return []
    n = _Names(pov)
    mover, opp = board.turn, not board.turn
    piece = board.piece_at(move.from_square)
    after = board.copy()
    after.push(move)
    to = move.to_square
    ideas: List[dict] = []
    keys = set()

    def add(idea):
        if idea["key"] not in keys:
            keys.add(idea["key"])
            ideas.append(idea)

    # Mate.
    if after.is_checkmate():
        add(_idea("checkmate", "is checkmate"))
        return ideas
    if mate_in and mate_in > 0:
        txt = ("forces checkmate on the next move" if mate_in == 1
               else f"starts a forced checkmate in {mate_in} moves")
        add(_idea("forced_mate", txt, mate_in=mate_in))

    # What it captures.
    victim = board.piece_at(to) if not board.is_en_passant(move) else chess.Piece(chess.PAWN, opp)
    gained = _val(victim) if board.is_capture(move) else 0
    moved_val = _val(after.piece_at(to))
    recapturable = bool(after.attackers(opp, to))
    if victim and board.is_capture(move):
        vname = n.piece(board, to) if not board.is_en_passant(move) else f"{n.owner(opp)} pawn"
        if gained <= _recaptures(board, move):
            add(_idea("recapture", f"takes back on {chess.square_name(to)}, restoring the material balance",
                      square=chess.square_name(to)))
        elif not recapturable:
            add(_idea("wins_material", f"takes {vname} for free",
                      square=chess.square_name(to), piece=NAME[victim.piece_type]))
        elif gained > moved_val and piece.piece_type != chess.KING:
            add(_idea("wins_material",
                      f"takes {vname}; even if it's taken back, the {NAME[victim.piece_type]} "
                      f"is worth more than the {NAME[piece.piece_type]}",
                      square=chess.square_name(to), piece=NAME[victim.piece_type]))
        elif gained == moved_val:
            add(_idea("trade", f"trades {n.owner(mover)} {NAME[piece.piece_type]} for "
                      f"{vname}", square=chess.square_name(to)))

    # Sacrifice: the moved piece can now be won for less than it's worth.
    if (piece.piece_type not in (chess.KING, chess.PAWN) and is_hanging(after, to)
            and moved_val - gained >= 2):
        add(_idea("sacrifice",
                  f"offers {n.owner(mover)} {NAME[piece.piece_type]} on {chess.square_name(to)} "
                  f"as a sacrifice", square=chess.square_name(to), piece=NAME[piece.piece_type]))

    if move.promotion:
        add(_idea("promotion", f"promotes the pawn to a {NAME[move.promotion]}"))

    # Checks.
    checkers = after.checkers()
    if len(checkers) >= 2:
        add(_idea("double_check", "gives double check, so the king has to move"))
    elif checkers and to not in checkers and not board.is_castling(move):
        csq = next(iter(checkers))
        add(_idea("discovered_attack",
                  f"uncovers a check from {n.piece(after, csq)}",
                  square=chess.square_name(csq)))

    # Fork by the moved piece.
    targets = fork_targets(after, to)
    if len(targets) >= 2:
        add(_idea("fork", f"forks {_join([n.piece(after, t) for t in targets])}",
                  targets=[chess.square_name(t) for t in targets]))

    # Discovered attack: a piece behind the moved one now hits something.
    if "discovered_attack" not in keys and "double_check" not in keys:
        for s in after.pieces(chess.BISHOP, mover) | after.pieces(chess.ROOK, mover) \
                | after.pieces(chess.QUEEN, mover):
            if s == to or board.piece_at(s) != after.piece_at(s):
                continue
            new = after.attacks(s) & ~board.attacks(s)
            hits = [t for t in new if after.piece_at(t) and after.piece_at(t).color == opp
                    and (after.piece_at(t).piece_type == chess.KING
                         or _val(after.piece_at(t)) > _val(after.piece_at(s))
                         or (after.piece_at(t).piece_type != chess.PAWN
                             and not after.attackers(opp, t)))]
            if hits:
                t = max(hits, key=lambda q: _val(after.piece_at(q)))
                add(_idea("discovered_attack",
                          f"opens the line for {n.piece(after, s)} to attack {n.piece(after, t)}",
                          square=chess.square_name(s), target=chess.square_name(t)))
                break

    # Pins and skewers along the moved piece's lines.
    for d in _dirs(piece.piece_type if not move.promotion else move.promotion):
        hits = _ray(after, to, d, 2)
        if len(hits) < 2:
            continue
        front, back = (after.piece_at(h) for h in hits)
        if front.color != opp or back.color != opp:
            continue
        if front.piece_type != chess.KING and (back.piece_type == chess.KING
                                               or _val(back) > _val(front)) \
                and front.piece_type != chess.PAWN:
            behind = "the king" if back.piece_type == chess.KING else n.piece(after, hits[1])
            add(_idea("pin", f"pins {n.piece(after, hits[0])} against {behind}",
                      pinned=chess.square_name(hits[0]), behind=chess.square_name(hits[1])))
        elif (front.piece_type in (chess.KING, chess.QUEEN, chess.ROOK)
              and _val(front) > _val(back) and back.piece_type != chess.PAWN
              and _val(back) >= 3 and (back.piece_type == chess.KING
                                       or not after.attackers(opp, hits[1])
                                       or _val(back) > moved_val)):
            add(_idea("skewer",
                      f"skewers {n.piece(after, hits[0])}: once it moves, "
                      f"{n.piece(after, hits[1])} behind it can be taken",
                      front=chess.square_name(hits[0]), back=chess.square_name(hits[1])))

    # Plain check (when it's not already part of something bigger).
    if checkers and not keys & {"double_check", "discovered_attack", "fork", "skewer"}:
        add(_idea("check", "gives check, so the reply is forced"))

    # Threats the move creates.
    if not after.is_check():
        mates = _threatened_mates(after, mover)
        if mates and not _mates_in_one(board):
            b = after.copy(stack=False)
            b.push(chess.Move.null())
            add(_idea("mate_threat", f"threatens checkmate with {_san(b, mates[0])}",
                      move=_san(b, mates[0])))
    if "fork" not in keys:
        threats = [t for t in after.attacks(to)
                   if after.piece_at(t) and after.piece_at(t).color == opp
                   and after.piece_at(t).piece_type not in (chess.KING, chess.PAWN)
                   and t != to
                   and (not after.attackers(opp, t) or _val(after.piece_at(t)) > moved_val)
                   and chess.square_name(t) not in {i["facts"].get("pinned") for i in ideas}]
        if threats:
            t = max(threats, key=lambda q: _val(after.piece_at(q)))
            why = ("which has no defender" if not after.attackers(opp, t)
                   else f"which is worth more than the {NAME[after.piece_at(to).piece_type]} attacking it")
            add(_idea("threat", f"attacks {n.piece(after, t)}, {why}",
                      target=chess.square_name(t)))

    # Defence: a mate threat stopped, a piece rescued.
    before_mates = _threatened_mates(board, opp)
    if before_mates and not _mates_in_one(after):
        b = board.copy(stack=False)
        b.push(chess.Move.null())
        add(_idea("stops_mate", f"stops the mate threat {_san(b, before_mates[0])}",
                  move=_san(b, before_mates[0])))
    saved = []
    for sq, p in board.piece_map().items():
        if p.color != mover or p.piece_type in (chess.KING, chess.PAWN):
            continue
        if not is_hanging(board, sq):
            continue
        now = to if sq == move.from_square else sq
        if after.piece_at(now) and after.piece_at(now).color == mover and not is_hanging(after, now):
            saved.append((sq, now))
    if saved and not keys & {"sacrifice", "recapture"}:
        sq, now = max(saved, key=lambda s: _val(board.piece_at(s[0])))
        p = board.piece_at(sq)
        if sq == move.from_square:
            txt = f"moves {n.piece(board, sq)} out of danger"
        elif board.is_capture(move) and sq not in board.attackers(opp, sq) and to in board.attackers(opp, sq):
            txt = f"removes the attacker of {n.piece(board, sq)}"
        else:
            txt = f"protects {n.piece(board, sq)}, which was under attack"
        add(_idea("saves_piece", txt, square=chess.square_name(sq)))

    # Quieter, positional ideas.
    if piece.piece_type == chess.PAWN and not move.promotion and _is_passed(after, to):
        rank = chess.square_rank(to) if mover == chess.WHITE else 7 - chess.square_rank(to)
        if rank >= 4:
            add(_idea("passed_pawn",
                      f"pushes a passed pawn to {chess.square_name(to)}; no enemy pawn can stop it, "
                      f"so pieces have to"))
    if board.is_castling(move):
        add(_idea("castles", "castles, tucking the king away and bringing the rook toward the centre"))
    elif (board.fullmove_number <= 12 and piece.piece_type in (chess.KNIGHT, chess.BISHOP)
          and chess.square_rank(move.from_square) == (0 if mover == chess.WHITE else 7)):
        add(_idea("develops", f"develops the {NAME[piece.piece_type]}, bringing another piece into play"))
    elif (board.fullmove_number <= 10 and piece.piece_type == chess.PAWN
          and to in (chess.D4, chess.E4, chess.D5, chess.E5)):
        add(_idea("centre", "takes space in the centre"))
    if board.is_check() and not ideas:
        add(_idea("escapes_check", "gets out of check"))

    ideas.sort(key=lambda i: ORDER.index(i["key"]))
    return ideas


# --------------------------------------------------------------------------
# The line that follows
# --------------------------------------------------------------------------

def _was_capture(b: chess.Board) -> bool:
    prev = b.copy()
    last = prev.pop()
    return prev.is_capture(last)


def _settled(board: chess.Board, line: List[chess.Move]) -> List[chess.Move]:
    """`line` cut back so it doesn't end in the middle of an exchange: drop
    final captures that could simply be taken back."""
    b = board.copy(stack=False)
    legal: List[chess.Move] = []
    for mv in line:
        if mv not in b.legal_moves:
            break
        legal.append(mv)
        b.push(mv)
    while legal and _was_capture(b) and b.attackers(b.turn, legal[-1].to_square):
        legal.pop()
        b.pop()
    return legal


def line_outcome(board: chess.Board, line: List[chess.Move], *, pov: Optional[bool] = None,
                 eval_cp: Optional[int] = None, max_plies: int = 6,
                 sacrifice: bool = False) -> Optional[str]:
    """What the engine's `line` from `board` achieves for the side to move,
    in words: mate, or material won. `eval_cp` is the engine's evaluation for
    that side after the line's first move; a material claim the evaluation
    doesn't back up is dropped, and so are final captures that could just be
    taken back. Being down material is only mentioned for a `sacrifice`,
    where it's the point."""
    n = _Names(pov)
    mover = board.turn
    text, end = format_line(board, line, max_plies)
    if not text:
        return None
    if end.is_checkmate():
        return "it ends in checkmate"
    line = _settled(board, line[:max_plies])
    b = board.copy(stack=False)
    best_victim = None
    for mv in line:
        if mv not in b.legal_moves:
            break
        if b.turn == mover and b.is_capture(mv):
            v = b.piece_at(mv.to_square)
            if v and (best_victim is None or _val(v) > _val(best_victim[0])):
                best_victim = (v, mv.to_square)
        b.push(mv)
    # Count from before a capture the line starts by answering.
    base = _baseline(board, line[0] if line else None)
    net = line_swing(board, line)
    if base is not board:
        net += _material_for(board, mover) - _material_for(base, mover)
    if net >= 1 and (eval_cp is None or eval_cp >= net * 60 - 50):
        unit = "point" if net == 1 else "points"
        who = n.side(mover)
        tail = ""
        if best_victim and 3 <= _val(best_victim[0]) <= net + 1:
            tail = f", having won the {NAME[best_victim[0].piece_type]}"
        return f"{who} {n.verb(mover, 'come', 'comes')} out about {net} {unit} of material ahead{tail}"
    if sacrifice and net <= -2 and eval_cp is not None and eval_cp >= 0:
        who = n.side(mover)
        obj = who if n.pov is None else ("you" if mover == n.pov else "them")
        return (f"{who} {n.verb(mover, 'are', 'is')} {-net} points down in material, "
                f"but the engine still rates the position well for {obj}")
    return None


def explain(board: chess.Board, move: chess.Move, follow: List[chess.Move], *,
            pov: Optional[bool] = None, mate_in: Optional[int] = None,
            eval_cp: Optional[int] = None, max_ideas: int = 3) -> Optional[dict]:
    """Everything we can say about why `move` works: its ideas, the engine's
    line that follows (`follow` starts with the reply to `move`), and what
    that line wins. Returns None for an illegal move.

        {"san": "Nd5", "ideas": [...], "labels": ["Fork"],
         "because": "Nd5 forks the queen on c7 and the rook on e7.",
         "line": "14.Nd5 Qd8 15.Nxe7+", "outcome": "...", "tactical": True}
    """
    if move not in board.legal_moves:
        return None
    san = board.san(move)
    ideas = move_ideas(board, move, pov=pov, mate_in=mate_in)[:max_ideas]
    because = None
    if ideas:
        phrases = [i["text"] for i in ideas]
        because = f"{san} {phrases[0]}."
        if len(phrases) > 1:
            because += f" It also {_join(phrases[1:])}."
    full = [move] + list(follow)
    line, _ = format_line(board, full, 6)
    sac = any(i["key"] == "sacrifice" for i in ideas)
    outcome = (line_outcome(board, full, pov=pov, eval_cp=eval_cp, sacrifice=sac)
               if len(full) > 1 else None)
    return {
        "san": san,
        "ideas": ideas,
        "labels": [i["label"] for i in ideas],
        "because": because,
        "line": line if len(full) > 1 else None,
        "outcome": outcome,
        "tactical": any(i["key"] in TACTICAL for i in ideas),
        "attacking": any(i["key"] in ATTACKING for i in ideas),
    }


def worth_saying(ex: Optional[dict]) -> bool:
    """Does `explain` have more to say than "gets out of check"?"""
    if not ex:
        return False
    return bool(ex["outcome"]) or any(
        i["key"] not in ("escapes_check", "trade") for i in ex["ideas"])


def is_brilliant(ex: Optional[dict], loss: int, before_mover: int, after_mover: int) -> bool:
    """A sound sacrifice: the move offers material, costs (almost) nothing by
    the engine's judgement, and wasn't played from an already crushing
    position where anything wins."""
    if not ex:
        return False
    keys = {i["key"] for i in ex["ideas"]}
    return ("sacrifice" in keys and loss <= 20 and after_mover >= -50
            and (before_mover < 500 or "forced_mate" in keys))


def summary(ex: Optional[dict]) -> Optional[str]:
    """One or two sentences from `explain`: the reason, then the line."""
    if not ex:
        return None
    parts = []
    if ex["because"]:
        parts.append(ex["because"])
    if ex["line"]:
        tail = f", and {ex['outcome']}" if ex["outcome"] else ""
        parts.append(f"The engine's line: {ex['line']}{tail}.")
    return " ".join(parts) or None
