"""The rules behind a player's progress, on plain data with no storage.

These decide which habit to work on, when it graduates, and when a mistake
card comes back. `profile.py` applies them to its SQLite file. When progress is
kept in the visitor's browser, the `/api/progress/*` routes apply them to what
the page sends. Nothing here reads or writes anything.

Records are dicts with the same field names as the tables in `profile.py`:
games are {uuid, end_time, causes}, habits are {habit_key, started_at,
baseline_per_game, status, graduated_at}.
"""
from __future__ import annotations

import hashlib
from typing import Dict, List, Optional, Tuple

import chess

from .motifs import CAUSES, NAME

# Which habit to work on first: beginner basics (don't hang pieces, look at
# the opponent's threats) before pattern knowledge and opening style.
LADDER = ["hung_piece", "ignored_threat", "walked_into_mate", "missed_free_piece",
          "allowed_fork", "missed_mate", "missed_fork", "allowed_tactic",
          "clock_panic", "threw_win", "early_queen", "late_castle"]

WINDOW = 20               # recent games used to pick a habit and its baseline
TRIGGER_RATE = 0.25       # a ladder cause qualifies at this many per game
MIN_GAMES = 3             # games since start before we report a current rate
GRADUATE_GAMES = 10       # games since start before a habit can graduate
GRADUATE_FRACTION = 0.4   # ...once its rate is at most this share of baseline

# An if-then plan per cause: a concrete trigger and the check to make.
IF_THEN: Dict[str, str] = {
    "hung_piece": "When I'm about to move, I'll ask: can this piece be taken, and is it defended?",
    "ignored_threat": "When my opponent moves, I'll ask: what does that move attack?",
    "walked_into_mate": "When I'm about to move, I'll look at every check my opponent could give next.",
    "missed_free_piece": "When it's my turn, I'll look at every capture first: is any enemy piece undefended?",
    "allowed_fork": "When I'm about to move, I'll look for a square where one enemy piece could attack two of mine.",
    "missed_mate": "When the enemy king looks exposed, I'll check every check before anything else.",
    "missed_fork": "When it's my turn, I'll look for a move that attacks two things at once.",
    "allowed_tactic": "When I'm about to move, I'll check every capture and check my opponent has in reply.",
    "clock_panic": "When I reach move 10, I'll glance at my clock and play simple moves faster if I'm behind.",
    "threw_win": "When I'm winning, I'll trade pieces and check my opponent's threats before every move.",
    "early_queen": "When I want to move my queen in the first five moves, I'll develop a knight or bishop instead.",
    "late_castle": "When my knights and bishops are out, I'll castle before starting anything else.",
}

# Spaced repetition for the mistake trainer: days until a card comes back after
# each correct answer in a row. A wrong answer sends it back to the start and
# shows it again soon; a card answered right at the last step is retired.
SCHEDULE_DAYS = [1, 3, 7, 14, 30, 90]
RETRY_SECONDS = 10 * 60


# --------------------------------------------------------------------------
# Game history
# --------------------------------------------------------------------------

def game_facts(games: list, evals: dict) -> List[dict]:
    """{uuid, end_time, causes} for every game that has an engine eval, with
    only the known causes that happened. `games` are ParsedGames; `evals` maps
    uuid -> GameEval."""
    out = []
    for g in games:
        ev = evals.get(g.uuid)
        if ev is None or not g.uuid:
            continue
        causes = {k: int(v) for k, v in (getattr(ev, "user_causes", None) or {}).items()
                  if k in CAUSES and v}
        out.append({"uuid": g.uuid, "end_time": int(g.end_time or 0), "causes": causes})
    return out


def _rate(games: List[dict], key: str) -> Optional[float]:
    """Mistakes of one cause per game, or None with no games."""
    if not games:
        return None
    return sum(g["causes"].get(key, 0) for g in games) / len(games)


def _since(games: List[dict], start: float, end: Optional[float] = None) -> List[dict]:
    """Games played after `start` (and up to `end`, if given)."""
    return [g for g in games if g["end_time"] > start and (end is None or g["end_time"] <= end)]


# --------------------------------------------------------------------------
# Picking and tracking the focus habit
# --------------------------------------------------------------------------

def pick_habit(recent: List[dict], skip: tuple = ()) -> Optional[str]:
    """The habit to work on, given the most recent games: the first ladder
    cause seen at least TRIGGER_RATE times per game, else the most frequent
    cause. Causes in `skip` (already graduated) are passed over."""
    totals: Dict[str, int] = {}
    for g in recent:
        for k, c in g["causes"].items():
            if k in CAUSES and k not in skip and c:
                totals[k] = totals.get(k, 0) + c
    if not totals:
        return None
    n = len(recent)
    for key in LADDER:
        if totals.get(key, 0) / n >= TRIGGER_RATE:
            return key
    order = LADDER + [k for k in CAUSES if k not in LADDER]
    return max(totals, key=lambda k: (totals[k], -order.index(k)))


def active_habit(habits: List[dict]) -> Optional[dict]:
    """The habit being worked on: the last active one. `habits` must be oldest
    first; the storage decides what that means (SQLite uses its row number)."""
    return next((h for h in reversed(habits) if h["status"] == "active"), None)


def _status(baseline: float, current: Optional[float]) -> str:
    """How the habit is going compared to where the player started."""
    if current is None:
        return "new"
    if current < baseline * 0.8 or (baseline == 0 and current == 0):
        return "improving"
    if current > baseline * 1.2:
        return "worse"
    return "steady"


def _fmt(rate: float) -> str:
    return f"{rate:.2f}".rstrip("0").rstrip(".") if rate else "0"


def _recent_wins(history: List[dict], habit: dict, current: Optional[float],
                 graduated: List[dict]) -> List[str]:
    """Short, honest notes on progress against the player's own past."""
    wins: List[str] = []
    key = habit["habit_key"]
    label = CAUSES[key]["label"].lower()
    for g in graduated[:2]:
        before = g["baseline_per_game"]
        after = _rate(_since(history, g["started_at"], g["graduated_at"]), g["habit_key"])
        wins.append(f"You graduated “{CAUSES[g['habit_key']]['label']}”: "
                    f"down from {_fmt(before)} to {_fmt(after or 0)} per game.")
    if habit["status"] == "graduated":
        return wins[:3]
    base = habit["baseline_per_game"]
    if current is not None and current < base:
        wins.append(f"{CAUSES[key]['label']} is down to {_fmt(current)} per game, "
                    f"from {_fmt(base)} when you started this focus.")
    since = _since(history, habit["started_at"])
    streak = 0
    for g in reversed(since):
        if g["causes"].get(key):
            break
        streak += 1
    if streak >= 3:
        wins.append(f"Your last {streak} games had no “{label}” moments.")
    if len(history) >= 20:
        def total(gs: List[dict]) -> float:
            return sum(sum(g["causes"].values()) for g in gs) / len(gs)
        last, prev = total(history[-10:]), total(history[-20:-10])
        if last < prev:
            wins.append(f"Fewer named mistakes in your last 10 games ({_fmt(last)} per game) "
                        f"than in the 10 before ({_fmt(prev)}).")
    return wins[:3]


def focus(games: List[dict], habits: List[dict], now: float,
          partial: bool = False) -> Tuple[Optional[dict], List[dict]]:
    """This week's focus, and the habit records that changed.

    `games` may be in any order; `habits` must be oldest first (see
    `active_habit`). Starts a new habit when there is none (or the last one
    graduated) and graduates one that has mostly gone away. The view is None
    when there's nothing to work on. A changed record keeps any extra fields it
    came with, so a storage can tell an update from a new habit. `partial` says
    that older games may have been left out."""
    history = sorted(games, key=lambda g: (g["end_time"], g["uuid"]))
    if not history:
        return None, []
    changed: List[dict] = []
    habit = active_habit(habits)
    graduated = sorted((h for h in habits if h["status"] == "graduated"),
                       key=lambda h: h["graduated_at"] or 0, reverse=True)
    if habit is None:
        recent = history[-WINDOW:]
        skip = tuple(g["habit_key"] for g in graduated)
        key = pick_habit(recent, skip) or pick_habit(recent)
        if key is None:
            return None, []
        habit = {"habit_key": key, "started_at": now,
                 "baseline_per_game": round(_rate(recent, key) or 0.0, 3),
                 "status": "active", "graduated_at": None}
        changed = [habit]

    since = _since(history, habit["started_at"])
    n = len(since)
    current = _rate(since, habit["habit_key"]) if n >= MIN_GAMES else None
    baseline = habit["baseline_per_game"]
    status = _status(baseline, current)
    if (n >= GRADUATE_GAMES and current is not None
            and current <= baseline * GRADUATE_FRACTION):
        habit = dict(habit, status="graduated", graduated_at=now)
        changed = [habit]
        status = "graduated"
        graduated = [habit] + graduated
    if partial:
        # The rate a habit ended at is only known if all its games are here.
        graduated = [g for g in graduated if g["started_at"] >= history[0]["end_time"]]
    wins = _recent_wins(history, habit, current, graduated)

    key = habit["habit_key"]
    meta = CAUSES[key]
    return {
        "key": key, "label": meta["label"], "kind": meta["kind"],
        "if_then": IF_THEN.get(key, meta["ask"]),
        "baseline_per_game": round(baseline, 2),
        "current_per_game": round(current, 2) if current is not None else None,
        "games_since_start": n,
        "started_at": habit["started_at"],
        "status": status,
        "recent_wins": wins,
    }, changed


# --------------------------------------------------------------------------
# Own-mistake cards (spaced repetition)
# --------------------------------------------------------------------------

def card_id(fen: str, played_uci: str) -> str:
    """Stable id for a mistake: the same position and wrong move is one card."""
    return hashlib.sha1(f"{fen}|{played_uci}".encode()).hexdigest()


def card_facts(mistakes: List[dict]) -> List[dict]:
    """The lasting fields of a card for each mistake (GameEval.user_mistakes_list
    entries), without a schedule. Mistakes without an engine best move are
    skipped, and a repeated one is kept once."""
    cards: Dict[str, dict] = {}
    for m in mistakes:
        if not m.get("best_uci") or not m.get("fen") or not m.get("played_uci"):
            continue
        cid = card_id(m["fen"], m["played_uci"])
        cards.setdefault(cid, {
            "card_id": cid, "fen": m["fen"], "best_uci": m["best_uci"],
            "best_san": m.get("best_san"), "played_uci": m["played_uci"],
            "played_san": m.get("played_san"), "cause": m.get("cause"),
            "what": m.get("what"), "ask": m.get("ask")})
    return list(cards.values())


def report_facts(games: list, evals: dict) -> dict:
    """`progress_facts` of a Deep report: what the page saves when progress is
    kept in the browser. Only facts about the player's public games, so the
    report can still be cached and shared."""
    mistakes = [m for ev in evals.values()
                for m in (getattr(ev, "user_mistakes_list", None) or [])]
    cards = []
    for c in card_facts(mistakes):
        card = {**c, **card_view({**c, "level": 0})}
        del card["level"]           # part of a visitor's schedule, not a fact
        cards.append(card)
    return {"games": game_facts(games, evals), "cards": cards}


def next_schedule(level: int, correct: bool, now: float) -> tuple:
    """(new level, due_at) after an answer; due_at is None once retired."""
    if not correct:
        return 0, now + RETRY_SECONDS
    if level >= len(SCHEDULE_DAYS):
        return level + 1, None
    return level + 1, now + SCHEDULE_DAYS[level] * 86400


GENERIC_IDEA = "Check every capture and every check first, yours and your opponent's."


def card_view(card: dict) -> dict:
    """What the trainer shows for a card: the position, a prompt, and a hint
    ladder (which piece, the idea, the move). The answer itself only appears
    as the last hint."""
    board = chess.Board(card["fen"])
    cause = card.get("cause")
    meta = CAUSES.get(cause or "", {})
    hints = []
    try:
        best = chess.Move.from_uci(card["best_uci"])
        piece = board.piece_at(best.from_square)
        if piece is not None:
            hints.append(f"Look at your {NAME[piece.piece_type]} on "
                         f"{chess.square_name(best.from_square)}.")
    except ValueError:
        pass
    hints.append(card.get("ask") or meta.get("ask") or GENERIC_IDEA)
    if card.get("best_san"):
        hints.append(f"The move is {card['best_san']}.")
    played = card.get("played_san") or card["played_uci"]
    return {
        "card_id": card["card_id"], "fen": card["fen"],
        "side": "white" if board.turn == chess.WHITE else "black",
        "cause": cause, "cause_label": meta.get("label"), "kind": meta.get("kind"),
        "prompt": f"Find a better move than {played}.",
        "played_san": played, "hints": hints, "level": card["level"],
    }
