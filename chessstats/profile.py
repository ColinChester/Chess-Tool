"""The player's coaching profile: what goes wrong in their games, over time.

Every Deep report records, per game, how often each named cause of a mistake
(see motifs.CAUSES) happened. From that history we pick one habit to work on
at a time (the "weekly focus"), remember the rate the player started from, and
tell them how they're doing against their own past self, never against other
players. A habit graduates once it has mostly gone away, and the next one on
the ladder takes its place.

The same store keeps the player's own mistakes as flash cards (the position
before the move, the move they played, the engine's better move) and brings
each one back on a spaced-repetition schedule until it sticks.

Storage is a small SQLite file (stdlib sqlite3). Its path comes from the
`PROFILE_DB` environment variable, defaulting to `.cache/profiles.sqlite3` in
the repo; `PROFILE_DB=off` turns the profile off entirely (nothing is read or
written). Each call opens its own connection under a module lock, so the store
is safe to use from the request threads and the background Deep jobs.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Optional

import chess

from .motifs import CAUSES, NAME

DEFAULT_DB = Path(__file__).resolve().parent.parent / ".cache" / "profiles.sqlite3"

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

_LOCK = threading.Lock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    username TEXT NOT NULL,
    uuid TEXT NOT NULL,
    end_time INTEGER NOT NULL,
    causes_json TEXT NOT NULL,
    PRIMARY KEY (username, uuid)
);
CREATE TABLE IF NOT EXISTS habits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    habit_key TEXT NOT NULL,
    started_at REAL NOT NULL,
    baseline_per_game REAL NOT NULL,
    status TEXT NOT NULL,
    graduated_at REAL
);
CREATE TABLE IF NOT EXISTS cards (
    username TEXT NOT NULL,
    card_id TEXT NOT NULL,
    fen TEXT NOT NULL,
    best_uci TEXT NOT NULL,
    best_san TEXT,
    played_uci TEXT NOT NULL,
    played_san TEXT,
    cause TEXT,
    what TEXT,
    ask TEXT,
    level INTEGER NOT NULL DEFAULT 0,
    due_at REAL,
    last_result TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (username, card_id)
);
"""


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def db_path() -> Optional[Path]:
    """Where the profile lives, or None when profiles are turned off."""
    raw = os.environ.get("PROFILE_DB", "").strip()
    if raw.lower() == "off":
        return None
    return Path(raw) if raw else DEFAULT_DB


def enabled() -> bool:
    return db_path() is not None


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    """A fresh connection with the schema in place, committed on success."""
    path = db_path()
    if path is None:
        raise RuntimeError("player profiles are turned off (PROFILE_DB=off)")
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(_SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()


def _now(now: Optional[float]) -> float:
    return time.time() if now is None else now


def _user(username: str) -> str:
    return username.strip().lstrip("@").lower()


# --------------------------------------------------------------------------
# Game history
# --------------------------------------------------------------------------

def record_games(username: str, games: list, evals: dict) -> int:
    """Store per-game cause counts for every game that has an engine eval.
    `games` are ParsedGames (uuid, end_time); `evals` maps uuid -> GameEval.
    Re-recording a game replaces its row. Returns the number stored."""
    if not enabled():
        return 0
    rows = []
    for g in games:
        ev = evals.get(g.uuid)
        if ev is None or not g.uuid:
            continue
        causes = {k: int(v) for k, v in (getattr(ev, "user_causes", None) or {}).items()
                  if k in CAUSES and v}
        rows.append((_user(username), g.uuid, int(g.end_time or 0), json.dumps(causes)))
    if rows:
        with _db() as conn:
            conn.executemany(
                "INSERT INTO games (username, uuid, end_time, causes_json) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(username, uuid) DO UPDATE SET end_time = excluded.end_time, "
                "causes_json = excluded.causes_json", rows)
    return len(rows)


def _history(conn: sqlite3.Connection, user: str) -> List[dict]:
    """All recorded games for a user, oldest first: [{end_time, causes}]."""
    cur = conn.execute("SELECT end_time, causes_json FROM games WHERE username = ? "
                       "ORDER BY end_time, uuid", (user,))
    return [{"end_time": r["end_time"], "causes": json.loads(r["causes_json"])} for r in cur]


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


def _active(conn: sqlite3.Connection, user: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM habits WHERE username = ? AND status = 'active' "
                        "ORDER BY id DESC LIMIT 1", (user,)).fetchone()


def current_habit_key(username: str) -> Optional[str]:
    """The active habit's cause key, without starting or graduating anything."""
    if not enabled():
        return None
    with _db() as conn:
        row = _active(conn, _user(username))
    return row["habit_key"] if row else None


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


def _recent_wins(history: List[dict], habit: sqlite3.Row, current: Optional[float],
                 graduated: List[sqlite3.Row]) -> List[str]:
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


def focus_habit(username: str, now: Optional[float] = None) -> Optional[dict]:
    """This week's focus: the habit to work on, the if-then plan, the rate it
    started at and the rate since, and a status. Starts a new habit when there
    is none (or the last one graduated) and graduates one that has mostly gone
    away. Returns None when profiles are off or there's nothing to work on."""
    if not enabled():
        return None
    user = _user(username)
    now = _now(now)
    with _db() as conn:
        history = _history(conn, user)
        if not history:
            return None
        habit = _active(conn, user)
        graduated = conn.execute(
            "SELECT * FROM habits WHERE username = ? AND status = 'graduated' "
            "ORDER BY graduated_at DESC", (user,)).fetchall()
        if habit is None:
            recent = history[-WINDOW:]
            skip = tuple(g["habit_key"] for g in graduated)
            key = pick_habit(recent, skip) or pick_habit(recent)
            if key is None:
                return None
            baseline = round(_rate(recent, key) or 0.0, 3)
            conn.execute("INSERT INTO habits (username, habit_key, started_at, "
                         "baseline_per_game, status) VALUES (?, ?, ?, ?, 'active')",
                         (user, key, now, baseline))
            habit = _active(conn, user)

        since = _since(history, habit["started_at"])
        n = len(since)
        current = _rate(since, habit["habit_key"]) if n >= MIN_GAMES else None
        baseline = habit["baseline_per_game"]
        status = _status(baseline, current)
        if (n >= GRADUATE_GAMES and current is not None
                and current <= baseline * GRADUATE_FRACTION):
            conn.execute("UPDATE habits SET status = 'graduated', graduated_at = ? "
                         "WHERE id = ?", (now, habit["id"]))
            status = "graduated"
            habit = conn.execute("SELECT * FROM habits WHERE id = ?", (habit["id"],)).fetchone()
            graduated = [habit] + list(graduated)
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
    }


# --------------------------------------------------------------------------
# Own-mistake trainer (spaced repetition)
# --------------------------------------------------------------------------

def card_id(fen: str, played_uci: str) -> str:
    """Stable id for a mistake: the same position and wrong move is one card."""
    return hashlib.sha1(f"{fen}|{played_uci}".encode()).hexdigest()


def add_cards(username: str, mistakes: List[dict], now: Optional[float] = None) -> int:
    """Add the player's mistakes (GameEval.user_mistakes_list entries) as new
    cards, due now. Cards already in the deck keep their schedule. Mistakes
    without an engine best move are skipped. Returns the number added."""
    if not enabled():
        return 0
    user, now = _user(username), _now(now)
    rows = []
    for m in mistakes:
        if not m.get("best_uci") or not m.get("fen") or not m.get("played_uci"):
            continue
        rows.append((user, card_id(m["fen"], m["played_uci"]), m["fen"], m["best_uci"],
                     m.get("best_san"), m["played_uci"], m.get("played_san"), m.get("cause"),
                     m.get("what"), m.get("ask"), now, now))
    if not rows:
        return 0
    with _db() as conn:
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO cards (username, card_id, fen, best_uci, best_san, "
            "played_uci, played_san, cause, what, ask, level, due_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)", rows)
        return conn.total_changes - before


def get_card(username: str, cid: str) -> Optional[dict]:
    """One card as a dict, or None if the player has no such card."""
    if not enabled():
        return None
    with _db() as conn:
        row = conn.execute("SELECT * FROM cards WHERE username = ? AND card_id = ?",
                           (_user(username), cid)).fetchone()
    return dict(row) if row else None


def due_cards(username: str, limit: int = 10, now: Optional[float] = None) -> List[dict]:
    """Cards due for review: ones matching the current focus habit first,
    then the longest overdue. Retired cards are never due."""
    if not enabled():
        return []
    user, now = _user(username), _now(now)
    with _db() as conn:
        habit = _active(conn, user)
        focus = habit["habit_key"] if habit else None
        rows = conn.execute(
            "SELECT * FROM cards WHERE username = ? AND due_at IS NOT NULL AND due_at <= ? "
            "ORDER BY CASE WHEN cause = ? THEN 0 ELSE 1 END, due_at, created_at LIMIT ?",
            (user, now, focus, max(0, int(limit)))).fetchall()
    return [dict(r) for r in rows]


def next_schedule(level: int, correct: bool, now: float) -> tuple:
    """(new level, due_at) after an answer; due_at is None once retired."""
    if not correct:
        return 0, now + RETRY_SECONDS
    if level >= len(SCHEDULE_DAYS):
        return level + 1, None
    return level + 1, now + SCHEDULE_DAYS[level] * 86400


def answer_card(username: str, cid: str, correct: bool,
                now: Optional[float] = None) -> Optional[dict]:
    """Record an answer and reschedule the card. Returns the updated card, or
    None if the player has no such card."""
    if not enabled():
        return None
    user, now = _user(username), _now(now)
    with _db() as conn:
        row = conn.execute("SELECT * FROM cards WHERE username = ? AND card_id = ?",
                           (user, cid)).fetchone()
        if row is None:
            return None
        level, due = next_schedule(row["level"], correct, now)
        conn.execute("UPDATE cards SET level = ?, due_at = ?, last_result = ? "
                     "WHERE username = ? AND card_id = ?",
                     (level, due, "correct" if correct else "wrong", user, cid))
        card = dict(row)
    card.update(level=level, due_at=due, last_result="correct" if correct else "wrong")
    return card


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
