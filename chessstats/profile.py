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

The rules are in `progress.py`; this module applies them to a small SQLite file
(stdlib sqlite3). Its path comes from the `PROFILE_DB` environment variable,
defaulting to `.cache/profiles.sqlite3` in the repo; `PROFILE_DB=off` turns the
profile off entirely (nothing is read or written). So does
`PROGRESS_STORE=browser`, where each visitor's browser keeps their progress and
the `/api/progress/*` routes apply the same rules to it. Each call opens its own
connection under a module lock, so the store is safe to use from the request
threads and the background Deep jobs.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List, Optional

from .progress import (  # noqa: F401  (some are only used through this module)
    IF_THEN, LADDER, SCHEDULE_DAYS, active_habit, card_facts, card_id, card_view, focus,
    game_facts, next_schedule, pick_habit)

DEFAULT_DB = Path(__file__).resolve().parent.parent / ".cache" / "profiles.sqlite3"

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

def progress_store() -> str:
    """Who keeps players' progress: "browser" (PROGRESS_STORE=browser) or
    "server", the default."""
    raw = os.environ.get("PROGRESS_STORE", "").strip().lower()
    return "browser" if raw == "browser" else "server"


def db_path() -> Optional[Path]:
    """Where the profile lives, or None when the server keeps no profiles."""
    if progress_store() == "browser":
        return None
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
        raise RuntimeError("player profiles are turned off on this server")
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
    rows = [(_user(username), g["uuid"], g["end_time"], json.dumps(g["causes"]))
            for g in game_facts(games, evals)]
    if rows:
        with _db() as conn:
            conn.executemany(
                "INSERT INTO games (username, uuid, end_time, causes_json) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(username, uuid) DO UPDATE SET end_time = excluded.end_time, "
                "causes_json = excluded.causes_json", rows)
    return len(rows)


def _history(conn: sqlite3.Connection, user: str) -> List[dict]:
    """All recorded games for a user: [{uuid, end_time, causes}]."""
    cur = conn.execute("SELECT uuid, end_time, causes_json FROM games WHERE username = ?",
                       (user,))
    return [{"uuid": r["uuid"], "end_time": r["end_time"],
             "causes": json.loads(r["causes_json"])} for r in cur]


# --------------------------------------------------------------------------
# The focus habit
# --------------------------------------------------------------------------

def _habits(conn: sqlite3.Connection, user: str) -> List[dict]:
    """All of a user's habits, oldest first, with their row numbers."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM habits WHERE username = ? ORDER BY id", (user,))]


def current_habit_key(username: str) -> Optional[str]:
    """The active habit's cause key, without starting or graduating anything."""
    if not enabled():
        return None
    with _db() as conn:
        habit = active_habit(_habits(conn, _user(username)))
    return habit["habit_key"] if habit else None


def focus_habit(username: str, now: Optional[float] = None) -> Optional[dict]:
    """This week's focus (see progress.focus), saving a habit that starts or
    graduates. None when profiles are off or there's nothing to work on."""
    if not enabled():
        return None
    user = _user(username)
    now = float(_now(now))
    with _db() as conn:
        view, changed = focus(_history(conn, user), _habits(conn, user), now)
        for h in changed:
            if "id" in h:
                conn.execute("UPDATE habits SET status = ?, graduated_at = ? WHERE id = ?",
                             (h["status"], h["graduated_at"], h["id"]))
            else:
                conn.execute("INSERT INTO habits (username, habit_key, started_at, "
                             "baseline_per_game, status, graduated_at) VALUES (?, ?, ?, ?, ?, ?)",
                             (user, h["habit_key"], h["started_at"], h["baseline_per_game"],
                              h["status"], h["graduated_at"]))
    return view


# --------------------------------------------------------------------------
# The mistake deck
# --------------------------------------------------------------------------

def add_cards(username: str, mistakes: List[dict], now: Optional[float] = None) -> int:
    """Add the player's mistakes (GameEval.user_mistakes_list entries) as new
    cards, due now. Cards already in the deck keep their schedule. Mistakes
    without an engine best move are skipped. Returns the number added."""
    if not enabled():
        return 0
    user, now = _user(username), _now(now)
    rows = [(user, c["card_id"], c["fen"], c["best_uci"], c["best_san"], c["played_uci"],
             c["played_san"], c["cause"], c["what"], c["ask"], now, now)
            for c in card_facts(mistakes)]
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
        habit = active_habit(_habits(conn, user))
        focus_key = habit["habit_key"] if habit else None
        rows = conn.execute(
            "SELECT * FROM cards WHERE username = ? AND due_at IS NOT NULL AND due_at <= ? "
            "ORDER BY CASE WHEN cause = ? THEN 0 ELSE 1 END, due_at, created_at LIMIT ?",
            (user, now, focus_key, max(0, int(limit)))).fetchall()
    return [dict(r) for r in rows]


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
