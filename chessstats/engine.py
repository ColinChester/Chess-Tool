"""Stockfish-powered per-game analysis (the deep/engine pass).

Statistical analysis (analysis.py) runs with no engine. When Stockfish is
available, `EngineAnalyzer` evaluates every position of each game and derives
the metrics the dashboard's detail panels need:

  * centipawn loss per move -> blunders / mistakes / inaccuracies
  * evaluation after move 15 (the "opening score")
  * the best advantage / worst disadvantage the user reached
  * the evaluation at the moment a game became an endgame

Results are cached to disk per game (keyed by uuid + player side + depth), so a re-run only
evaluates games it hasn't seen before.

Enable: `brew install stockfish` (or set STOCKFISH_PATH).
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import threading
from collections import deque
from concurrent.futures import CancelledError
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

import chess

from . import ideas, motifs
from .cache import BoundedTTLCache
from .pgn import ParsedGame
from .positions import position_error

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "engine"

def _env_int(name: str, default: int, lo: int = 1) -> int:
    try:
        return max(lo, int(os.environ.get(name, default)))
    except ValueError:
        return default


# Stockfish defaults to 1 thread / 16 MB hash, which wastes most machines.
# The shared (latency-sensitive) engine gets every core and a big hash; each
# bulk worker is single-threaded, and the pool leaves one core for the server.
# On a small host (a container can see far more cores than it may use), cap
# these with ENGINE_THREADS / ENGINE_HASH_MB / ENGINE_BULK_HASH_MB so the
# engine processes fit in its memory.
_CPUS = _env_int("ENGINE_THREADS", os.cpu_count() or 2)
_SHARED_HASH_MB = _env_int("ENGINE_HASH_MB", 256)
_BULK_HASH_MB = _env_int("ENGINE_BULK_HASH_MB", 64)

# Seconds one search may take before Stockfish counts as hung and is killed.
# Searches normally end at their depth, so this is far above any real one.
SEARCH_TIMEOUT = _env_int("ENGINE_SEARCH_TIMEOUT", 120)
# Seconds Stockfish may take to start, and to exit when asked to. Starting uses
# enough CPU to take several seconds on a tenth of a core.
START_TIMEOUT = 30
# A bulk run gives up on its remaining games after this many timeouts: one can
# be bad luck, but an engine that keeps hanging would use the full time limit
# on every game.
MAX_TIMEOUTS = 2


class EngineTimeout(TimeoutError):
    """Stockfish didn't finish a search in SEARCH_TIMEOUT and was killed."""


# What a visitor is told when that happens to their review or move.
TIMEOUT_MESSAGE = "Stockfish took too long and was stopped. Please try again."


class _FairLock:
    """A lock handed to waiters in arrival order. With a plain Lock, a review
    that releases the engine and takes it again for its next position would
    usually win the race and starve everyone else."""

    def __init__(self):
        self._mutex = threading.Lock()
        self._held = False
        self._queue: deque = deque()

    @property
    def waiting(self) -> int:
        return len(self._queue)

    def __enter__(self):
        with self._mutex:
            if not self._held:
                self._held = True
                return
            turn = threading.Event()
            self._queue.append(turn)
        turn.wait()

    def __exit__(self, *exc):
        with self._mutex:
            if self._queue:
                self._queue.popleft().set()     # still held, by the next waiter
            else:
                self._held = False


# How many game reviews are running. A visitor is waiting for each of them, so
# background work should make way.
_REVIEWS_LOCK = threading.Lock()
_REVIEWS = 0


@contextmanager
def _counted_review():
    global _REVIEWS
    with _REVIEWS_LOCK:
        _REVIEWS += 1
    try:
        yield
    finally:
        with _REVIEWS_LOCK:
            _REVIEWS -= 1


def review_running() -> bool:
    return _REVIEWS > 0


# One long-lived engine process serves review/grade requests, guarded by a
# lock (SimpleEngine is not safe for concurrent use). Respawned if it dies,
# and closed at interpreter exit so shutdown doesn't hang on its I/O thread.
_SHARED_LOCK = _FairLock()
_SHARED_ENGINE = None
_SHARED_CLOSED = False      # set at exit, so nothing respawns the engine


def _close_shared_engine() -> None:
    global _SHARED_ENGINE, _SHARED_CLOSED
    with _SHARED_LOCK:
        _SHARED_CLOSED = True
        if _SHARED_ENGINE is not None:
            try:
                _SHARED_ENGINE.close()
            except Exception:
                pass
            _SHARED_ENGINE = None


# SimpleEngine's I/O thread is non-daemon, and plain atexit handlers run only
# after non-daemon threads are joined — too late. threading's hook runs first.
try:
    threading._register_atexit(_close_shared_engine)
except AttributeError:  # Python < 3.9
    atexit.register(_close_shared_engine)

# What Stockfish said in recent reviews, so opening one again needs no new
# searches. Keyed by (moves, depth), because they describe only the positions: both
# players share them, and the words are written anew for each request.
# Value: {ply: (centipawns, mate, line)}, filled in as each search finishes, so a
# second request for a game still being reviewed carries on from there. The line
# is kept as text, which takes far less memory than Move objects.
_REVIEW_EVALS: BoundedTTLCache[dict] = BoundedTTLCache(100, ttl=1800)
_REVIEW_EVALS_LOCK = threading.Lock()


def _review_evals(moves: List[chess.Move], depth: int) -> dict:
    key = (" ".join(m.uci() for m in moves), depth)
    with _REVIEW_EVALS_LOCK:
        known = _REVIEW_EVALS.get(key)
        if known is None:
            known = {}
            _REVIEW_EVALS.set(key, known)
        return known


# Centipawn-loss thresholds for classifying a move (chess.com / Lichess-ish).
INACCURACY = 50
MISTAKE = 100
BLUNDER = 200
# Evals are clamped to this range before computing loss so a single decisive
# move (or mate score) doesn't produce absurd centipawn-loss values.
CLAMP = 1000


def stockfish_path() -> Optional[str]:
    return os.environ.get("STOCKFISH_PATH") or shutil.which("stockfish")


def _clamp(cp: int) -> int:
    return max(-CLAMP, min(CLAMP, cp))


# Point value of each piece, for naming the material a tactic wins/loses.
PIECE_PTS = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
             chess.ROOK: 5, chess.QUEEN: 9}
PIECE_NAME = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
              chess.ROOK: "rook", chess.QUEEN: "queen"}


def _material(board: chess.Board) -> int:
    """Material balance in points, from White's perspective."""
    bal = 0
    for p in board.piece_map().values():
        v = PIECE_PTS.get(p.piece_type, 0)
        bal += v if p.color == chess.WHITE else -v
    return bal


def _line_material_swing(board: chess.Board, pv: List[chess.Move]) -> int:
    """Material the side-to-move at `board` nets after playing out `pv` (points)."""
    mover = board.turn
    before = _material(board)
    b = board.copy()
    for mv in pv:
        if mv not in b.legal_moves:
            break
        b.push(mv)
    swing = _material(b) - before               # White's perspective
    return swing if mover == chess.WHITE else -swing


def _first_capture(board: chess.Board, pv: List[chess.Move]):
    """(san, captured-piece-name) of the first capturing move in `pv`, else None."""
    b = board.copy()
    for mv in pv:
        if mv not in b.legal_moves:
            break
        if b.is_capture(mv):
            victim = b.piece_at(mv.to_square)
            name = PIECE_NAME.get(victim.piece_type) if victim else "pawn"  # ep -> pawn
            try:
                san = b.san(mv)
            except Exception:
                san = mv.uci()
            return san, name
        b.push(mv)
    return None


# Move classifications (centipawn-loss based), chess.com-flavored.
def classify_move(loss: int, is_best: bool, ply: int, in_opening: bool,
                  before_mover: Optional[int] = None,
                  after_mover: Optional[int] = None) -> str:
    if is_best:
        return "Best"
    if in_opening and ply < 12 and loss < 30:
        return "Book"
    if loss < 20:
        return "Excellent"
    if loss < 50:
        return "Good"
    # "Miss": a winning position thrown away — you were clearly ahead and the
    # move squanders most of it. Takes precedence over Mistake/Blunder.
    if (before_mover is not None and after_mover is not None
            and before_mover >= 200 and after_mover < 100 and loss >= MISTAKE):
        return "Miss"
    if loss < 100:
        return "Inaccuracy"
    if loss < 200:
        return "Mistake"
    return "Blunder"


def explain_move(cls: str, loss: int, before_mover: int, after_mover: int,
                 played_san: str, best_san: Optional[str], signals: dict,
                 beginner: bool = False) -> Optional[str]:
    """A short, data-grounded note on why a move was good or bad. Evals are in
    centipawns from the moving side's perspective. `signals` carries facts mined
    from the engine's principal variations (see review_game)."""
    bm, am = before_mover / 100, after_mover / 100      # pawns, mover's side

    if cls in ("Inaccuracy", "Mistake", "Blunder", "Miss"):
        sev = {"Inaccuracy": "inaccurate", "Mistake": "a mistake",
               "Blunder": "a blunder", "Miss": "a missed win"}[cls]
        lead = (f"{played_san} throws away a winning position"
                if cls == "Miss" else f"{played_san} is {sev}")
        parts = [f"{lead}, giving up about {loss / 100:.1f} pawns."]

        # Why it's bad: concrete consequence the engine sees after this move.
        if signals.get("allows_mate"):
            parts.append(f"It walks into a forced mate in {signals['allows_mate']}.")
        elif signals.get("opp_wins"):
            reply_san, victim, pawns = signals["opp_wins"]
            pts = round(pawns)
            unit = "pawn" if pts == 1 else "pawns"
            parts.append(f"After {reply_san} the opponent wins about {pts} {unit} of material.")

        # The better choice, and what it would have done.
        if best_san:
            if signals.get("best_mates"):
                parts.append(f"Stockfish had {best_san}, forcing mate in {signals['best_mates']}.")
            elif signals.get("best_wins_material", 0) >= 1:
                parts.append(f"Stockfish preferred {best_san}, winning material.")
            elif signals.get("best_is_check"):
                parts.append(f"Stockfish preferred {best_san}, with check.")
            else:
                parts.append(f"Stockfish preferred {best_san}.")

        parts.append(f"The evaluation swings from {bm:+.1f} to {am:+.1f} for the side that moved.")
        return " ".join(parts)

    if cls == "Best" and (signals.get("best_is_capture") or signals.get("best_is_check")
                          or abs(am) >= 1.5):
        why = ("captures material" if signals.get("best_is_capture")
               else "gives a strong check" if signals.get("best_is_check")
               else "keeps your edge")
        return (f"Best move — {played_san} {why}." if beginner
                else f"Best move — {played_san} {why} ({am:+.1f}).")
    return None


# Below this rating, coaching text describes the position in words ("winning",
# "about equal") instead of pawn-unit evaluations.
BEGINNER_RATING = 1200


def coach_note(cls: str, before_mover: int, after_mover: int, played_san: str,
               best_san: Optional[str], findings: List[dict], *,
               reply_san: Optional[str] = None, beginner: bool = False,
               you: bool = True, mover_name: str = "You",
               reply_ex: Optional[dict] = None,
               best_ex: Optional[dict] = None) -> Optional[dict]:
    """Three-line coaching for a costly move: what happened, what was missed,
    and the question to ask next time. Every piece and square in the text
    comes from `findings` (see motifs.py) or from the engine's moves; when no
    cause could be verified we fall back to the engine's reply and best move.

    `reply_ex` and `best_ex` (from ideas.explain) say why the opponent's
    reply hurts and why the better move works, so the note doesn't stop at
    "it allows Nd5". Returns None for moves that weren't errors."""
    if cls not in ("Inaccuracy", "Mistake", "Blunder", "Miss"):
        return None
    sev = {"Inaccuracy": "an inaccuracy", "Mistake": "a mistake",
           "Blunder": "a blunder", "Miss": "a missed win"}[cls]
    primary = findings[0] if findings else None
    headline = f"{played_san} is {sev}."
    if primary:
        what, missed, ask = primary["what"], primary.get("missed"), primary["ask"]
    else:
        what = f"It allows {reply_san}." if reply_san and cls != "Inaccuracy" else None
        missed, ask = None, None
    why = _why_it_hurts(primary, reply_ex)
    if why and primary and primary["key"] == "walked_into_mate":
        missed = None                 # "they start it with ..." is in `why` now
    if not missed and best_san and best_san != played_san:
        missed = f"A better move was {best_san}."
    if not ask and cls != "Inaccuracy":
        ask = "Before you move, check every capture and check your opponent has in reply."
    better = None
    if best_san and best_san != played_san and ideas.worth_saying(best_ex):
        better = ideas.summary(best_ex)
    swing = motifs.swing_words(before_mover, after_mover, mover_name)
    evals = None if beginner else (
        f"Evaluation {before_mover / 100:+.1f} to {after_mover / 100:+.1f} for the side that moved.")
    also = [f["label"] for f in findings[1:]
            if f["key"] in ("threw_win", "clock_panic")]
    why_txt = (why if not why or why.startswith("How the mate") else f"Why that hurts: {why}")
    better_txt = f"Why {best_san} is better: {better}" if better else None
    parts = [headline, what, why_txt, missed, better_txt, swing, evals]
    text = " ".join(p for p in parts if p)
    if ask:
        text += f" Next time: {ask[0].lower()}{ask[1:]}" if you else ""
    return {
        "headline": headline, "what": what, "why": why, "missed": missed,
        "better": better, "ask": ask if you else None,
        "swing": swing, "evals": evals, "also": also,
        "cause": primary["key"] if primary else None,
        "cause_label": primary["label"] if primary else None,
        "kind": primary["kind"] if primary else None,
        "causes": [f["key"] for f in findings],
        "text": text,
    }


def _why_it_hurts(primary: Optional[dict], reply_ex: Optional[dict]) -> Optional[str]:
    """Why the opponent's reply is strong: the tactic it plays and the line
    that follows. For a mate we just show how it goes."""
    if not reply_ex or not reply_ex.get("line"):
        return None
    if primary and primary["key"] == "walked_into_mate":
        verb = "goes" if reply_ex.get("outcome") == "it ends in checkmate" else "starts"
        return f"How the mate {verb}: {reply_ex['line']}."
    if not (reply_ex.get("attacking") or reply_ex["outcome"]):
        return None      # a quiet or defensive reply doesn't explain the mistake
    return ideas.summary(reply_ex)


GOOD_HEADLINES = {
    "Brilliant": "{san} is brilliant: a sacrifice that works.",
    "Best": "{san} is the best move.",
    "Excellent": "{san} is excellent, practically as strong as the engine's choice.",
    "Good": "{san} is a good move.",
    "Book": "{san} is a known opening move.",
}


def praise_note(cls: str, before_mover: int, after_mover: int, played_san: str,
                best_san: Optional[str], ex: Optional[dict], *,
                beginner: bool = False, mover_name: str = "You") -> Optional[dict]:
    """The good-move counterpart of coach_note: what the move does and where
    the engine's line goes from it. `ex` comes from ideas.explain. Returns
    None for errors."""
    if cls not in GOOD_HEADLINES:
        return None
    headline = GOOD_HEADLINES[cls].format(san=played_san)
    why = ex["because"] if ex else None
    if not why:
        stand = motifs.standing(after_mover)
        subj = "you" if mover_name == "You" else mover_name
        why = ("It follows standard opening theory." if cls == "Book" else
               f"It's a quiet move that keeps {subj} {stand} without giving anything away.")
    line = None
    if ex and ex.get("line"):
        line = f"The engine's line: {ex['line']}"
        line += f", and {ex['outcome']}." if ex.get("outcome") else "."
    alt = None
    if best_san and best_san != played_san and cls in ("Excellent", "Good"):
        alt = f"The engine's top choice was {best_san}."
    evals = None if beginner else (
        f"Evaluation {before_mover / 100:+.1f} to {after_mover / 100:+.1f} for the side that moved.")
    text = " ".join(p for p in (headline, why, line, alt) if p)
    return {
        "kind": "good", "headline": headline, "why": why, "line": line, "alt": alt,
        "labels": ex["labels"] if ex else [], "tactical": bool(ex and ex["tactical"]),
        "evals": evals, "text": text,
    }


ERROR_CLASSES = ("Miss", "Blunder", "Mistake", "Inaccuracy")
START_FEN = chess.STARTING_FEN


def select_key_moments(moves: List[dict], focus_cause: Optional[str] = None,
                       limit: int = 3) -> List[dict]:
    """Pick at most `limit` moments of the user's game to lead the review with:
    the costliest mistake, one showing the pattern to work on (the player's
    focus habit if given, else this game's most frequent cause), and one move
    played well. Returned in game order."""
    user = [m for m in moves if m.get("is_user")]
    errors = [m for m in user if m["cls"] in ERROR_CLASSES and m["cls"] != "Inaccuracy"]
    picked: List[tuple] = []          # (kind, move)
    used = set()

    def take(kind, m):
        if m is not None and m["ply"] not in used and len(picked) < limit:
            picked.append((kind, m))
            used.add(m["ply"])

    if errors:
        take("biggest", max(errors, key=lambda m: m["cpl"]))
    causes: Dict[str, int] = {}
    for m in errors:
        c = (m.get("coach") or {}).get("cause")
        if c:
            causes[c] = causes.get(c, 0) + 1
    pattern = focus_cause if focus_cause in causes else (
        max(causes, key=lambda k: (causes[k], -motifs.PRIORITY.index(k))) if causes else None)
    if pattern:
        same = [m for m in errors if (m.get("coach") or {}).get("cause") == pattern
                and m["ply"] not in used]
        if same:
            take("pattern", max(same, key=lambda m: m["cpl"]))
    good = [m for m in user if m["cls"] in ("Brilliant", "Best") and m["ply"] > 8]
    if good:
        # Prefer a brilliant move, then a best move that plays a real tactic,
        # then one with something to say about it, then the latest one.
        take("good", max(good, key=lambda m: (
            m["cls"] == "Brilliant", bool((m.get("praise") or {}).get("tactical")),
            bool(m.get("explanation")), m["ply"])))

    out = []
    by_ply = {m["ply"]: m for m in moves}
    for kind, m in sorted(picked, key=lambda km: km[1]["ply"]):
        prev = by_ply.get(m["ply"] - 1)
        coach = m.get("coach") or {}
        title = {
            "biggest": "Biggest mistake",
            "pattern": f"Pattern to work on: {(coach.get('cause_label') or 'mistake').lower()}",
            "good": "Brilliant move" if m["cls"] == "Brilliant" else "Well played",
        }[kind]
        if kind == "pattern" and focus_cause and pattern == focus_cause:
            title = f"Your focus habit: {(coach.get('cause_label') or '').lower()}"
        out.append({
            "ply": m["ply"], "kind": kind, "title": title, "san": m["san"],
            "move_no": m["move_no"], "side": m["side"], "cls": m["cls"],
            "fen_before": prev["fen"] if prev else START_FEN,
            "played_uci": m["uci"], "best_uci": m.get("best_uci"),
            "best_san": m.get("best_san"), "coach": m.get("coach"),
            "praise": m.get("praise") if kind == "good" else None,
            "note": m.get("explanation") if kind == "good" else None,
        })
    return out


def _is_endgame_board(board: chess.Board) -> bool:
    """Queens off, or <= ~13 points of non-pawn material per the usual rule."""
    pieces = board.piece_map().values()
    nonpawn = sum(
        {chess.QUEEN: 9, chess.ROOK: 5, chess.BISHOP: 3, chess.KNIGHT: 3}.get(p.piece_type, 0)
        for p in pieces
    )
    queens = len(board.pieces(chess.QUEEN, chess.WHITE)) + len(board.pieces(chess.QUEEN, chess.BLACK))
    return nonpawn <= 16 or (queens == 0 and nonpawn <= 24)


def _explain_all(board: chess.Board, played: chess.Move, best: Optional[chess.Move],
                 best_pv: List[chess.Move], reply_pv: List[chess.Move], *,
                 pov: Optional[bool], before_mover: int, after_mover: int,
                 mate_before: Optional[int], mate_after: Optional[int],
                 error: bool):
    """ideas.explain for the played move, the opponent's reply to it and the
    engine's best move. `board` is the position before `played`; `best_pv`
    is the engine's line from there and `reply_pv` its line after `played`.
    Mate distances and evals are from the mover's side. The reply and the
    best move are only explained for errors, where the coach note uses them."""
    try:
        played_ex = ideas.explain(
            board, played, reply_pv, pov=pov,
            mate_in=mate_after if mate_after and mate_after > 0 else None,
            eval_cp=after_mover)
        reply_ex = best_ex = None
        if error:
            after = board.copy()
            after.push(played)
            if reply_pv and reply_pv[0] in after.legal_moves:
                reply_ex = ideas.explain(
                    after, reply_pv[0], reply_pv[1:], pov=pov,
                    mate_in=-mate_after - 1 if mate_after and mate_after < -1 else None,
                    eval_cp=-after_mover)
            if best is not None and best != played and best_pv and best_pv[0] == best:
                best_ex = ideas.explain(
                    board, best, best_pv[1:], pov=pov,
                    mate_in=mate_before - 1 if mate_before and mate_before > 1 else None,
                    eval_cp=before_mover)
        return played_ex, reply_ex, best_ex
    except Exception:          # explanations are a bonus; never break a review
        return None, None, None


@dataclass
class GameEval:
    uuid: str = ""
    user_color: str = "white"          # 'white' | 'black'
    result: str = "draw"
    time_class: str = ""
    opening_name: str = ""
    user_cpl: float = 0.0              # average centipawn loss (user moves)
    opp_cpl: float = 0.0
    user_blunders: int = 0
    user_mistakes: int = 0
    user_inaccuracies: int = 0
    opp_blunders: int = 0
    opp_mistakes: int = 0
    opp_inaccuracies: int = 0
    user_moves: int = 0
    move15_eval: Optional[int] = None  # cp from user's POV after 15 full moves
    max_adv: int = 0                   # best eval user reached (cp, user POV)
    min_adv: int = 0                   # worst eval user reached (cp, user POV)
    endgame_entry_eval: Optional[int] = None   # cp user POV when endgame began
    endgame_entry_ply: Optional[int] = None     # ply index the endgame began
    reached_endgame: bool = False
    user_eval_curve: List[int] = field(default_factory=list)  # cp user POV per ply
    # Named causes of the user's mistakes (motifs.CAUSES keys -> count), and
    # the mistake positions themselves (for the personal trainer).
    user_causes: Dict[str, int] = field(default_factory=dict)
    user_mistakes_list: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return self.__dict__

    @classmethod
    def from_dict(cls, d: dict) -> "GameEval":
        ge = cls()
        ge.__dict__.update(d)
        return ge


class EngineAnalyzer:
    # How many games timed out in the last `analyze`, and whether that made it
    # leave the remaining ones out.
    timeouts = 0
    gave_up = False

    def __init__(self, path: str, depth: int = 12, max_games: int = 30):
        import chess.engine  # lazy so the package imports without the binary
        self.path = path
        self.depth = depth
        self.max_games = max_games
        self._chess_engine = chess.engine
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    @classmethod
    def create(cls, depth: int = 12, max_games: int = 30) -> Optional["EngineAnalyzer"]:
        path = stockfish_path()
        if not path:
            return None
        try:
            return cls(path, depth=depth, max_games=max_games)
        except Exception:
            return None

    # -- engine processes --------------------------------------------------
    def _open(self, threads: int, hash_mb: int):
        engine = self._chess_engine.SimpleEngine.popen_uci(
            self.path, timeout=START_TIMEOUT)
        try:
            engine.configure({"Threads": threads, "Hash": hash_mb})
        except Exception:
            pass  # engine build without these options; run with its defaults
        return engine

    def _stop(self, engine) -> None:
        """Kill the engine process, whatever state it is in."""
        try:
            engine.close()
        except Exception:
            pass

    def _quit(self, engine) -> None:
        """Let the engine exit by itself, or kill it if it doesn't."""
        try:
            engine.quit()
        except Exception:
            pass
        finally:
            self._stop(engine)

    def _search(self, engine, board: chess.Board, depth: int):
        """Search `board` to `depth`. If that takes longer than SEARCH_TIMEOUT,
        kills the engine and raises EngineTimeout.

        python-chess has no timeout for a search limited by depth alone. A
        `Limit(time=...)` would give it one, but would also make a slow search
        return a shallower result that looks complete, so the engine is stopped
        from outside instead: killing it makes `analyse` raise."""
        # Whichever takes this first decides: the search ended, or it timed out.
        decided = threading.Lock()

        def expire():
            if decided.acquire(blocking=False):
                self._stop(engine)

        timer = threading.Timer(SEARCH_TIMEOUT, expire)
        timer.daemon = True
        timer.start()
        error = None
        try:
            info = engine.analyse(board, self._chess_engine.Limit(depth=depth))
        except CancelledError:      # it died before the search began
            error = self._chess_engine.EngineTerminatedError("Stockfish stopped")
        except Exception as e:
            error = e
        finally:
            timer.cancel()
        if not decided.acquire(blocking=False):
            raise EngineTimeout("Stockfish stopped responding") from error
        if error is not None:
            raise error
        return info

    @contextmanager
    def _shared_engine(self):
        """The persistent fully-threaded engine, for single-game review and
        drill grading. Serializes callers; recreated on the next request if
        anything goes wrong with the process."""
        global _SHARED_ENGINE
        with _SHARED_LOCK:
            if _SHARED_CLOSED:
                raise self._chess_engine.EngineTerminatedError("shutting down")
            if _SHARED_ENGINE is None:
                _SHARED_ENGINE = self._open(threads=_CPUS, hash_mb=_SHARED_HASH_MB)
            try:
                yield _SHARED_ENGINE
            except Exception:
                self._stop(_SHARED_ENGINE)
                _SHARED_ENGINE = None
                raise

    # -- cache -------------------------------------------------------------
    def _cache_key(self, g: ParsedGame) -> str:
        raw = g.uuid or g.url or "".join(m.san for m in g.moves)
        # A game has two players and GameEval holds the analysed player's
        # numbers, so the side is part of the key: analysing the same game for
        # the opponent must not return the first player's results.
        side = "w" if g.user_color == chess.WHITE else "b"
        # Bump the schema tag (v4) whenever GameEval's fields change so stale
        # cache entries are recomputed rather than loaded with missing fields.
        # Daily games have their own tag because older v4 entries blamed their
        # mistakes on the clock; live games keep their valid v4 results.
        tag = "v4-daily" if g.is_daily else "v4"
        h = hashlib.sha1(f"{raw}|{side}|d{self.depth}|{tag}".encode()).hexdigest()[:20]
        return h

    def _cache_path(self, g: ParsedGame) -> Path:
        return CACHE_DIR / f"{self._cache_key(g)}.json"

    # -- engine ------------------------------------------------------------
    def _white_pov_cp(self, engine, board: chess.Board) -> int:
        """Engine eval in centipawns from White's point of view."""
        if board.is_game_over():
            outcome = board.outcome()
            if outcome is None or outcome.winner is None:
                return 0
            return CLAMP if outcome.winner == chess.WHITE else -CLAMP
        info = self._search(engine, board, self.depth)
        score = info["score"].white().score(mate_score=CLAMP)
        return int(score) if score is not None else 0

    def _analyse(self, engine, board: chess.Board):
        """(cp, mate, pv) from White's point of view; pv capped at 6 moves."""
        if board.is_game_over():
            outcome = board.outcome()
            if outcome is None or outcome.winner is None:
                return 0, None, []
            return (CLAMP if outcome.winner == chess.WHITE else -CLAMP), None, []
        info = self._search(engine, board, self.depth)
        ws = info["score"].white()
        sc = ws.score(mate_score=CLAMP)
        return (int(sc) if sc is not None else 0), ws.mate(), list(info.get("pv", []))[:6]

    def _eval_game(self, engine, g: ParsedGame) -> GameEval:
        user_white = g.user_color == chess.WHITE
        ge = GameEval(
            uuid=g.uuid, result=g.user_result, time_class=g.time_class,
            opening_name=g.opening_name,
            user_color="white" if user_white else "black",
        )

        board = chess.Board()
        # Evaluate the starting position, then every position after each move,
        # keeping each position's best line and mate distance for diagnosis.
        cp0, mate0, pv0 = self._analyse(engine, board)
        white_curve, white_mate, pvs = [cp0], [mate0], [pv0]
        boards: List[chess.Board] = []
        played: List[chess.Move] = []
        for m in g.moves:
            try:
                mv = board.parse_san(m.san)
            except Exception:
                break
            boards.append(board.copy())
            played.append(mv)
            board.push(mv)
            cp, mate, pv = self._analyse(engine, board)
            white_curve.append(cp)
            white_mate.append(mate)
            pvs.append(pv)

        # User-POV eval curve.
        ge.user_eval_curve = [c if user_white else -c for c in white_curve]
        if ge.user_eval_curve:
            ge.max_adv = max(ge.user_eval_curve)
            ge.min_adv = min(ge.user_eval_curve)
        # Score after 15 full moves (ply 30).
        idx15 = min(30, len(ge.user_eval_curve) - 1)
        if idx15 >= 0:
            ge.move15_eval = ge.user_eval_curve[idx15]

        # Per-move centipawn loss + classification.
        user_losses: List[float] = []
        opp_losses: List[float] = []
        for i in range(len(white_curve) - 1):
            mover_white = (i % 2 == 0)
            before, after = _clamp(white_curve[i]), _clamp(white_curve[i + 1])
            loss = (before - after) if mover_white else (after - before)
            loss = max(0, loss)
            is_user = (mover_white == user_white)
            if is_user:
                user_losses.append(loss)
                if loss >= BLUNDER: ge.user_blunders += 1
                elif loss >= MISTAKE: ge.user_mistakes += 1
                elif loss >= INACCURACY: ge.user_inaccuracies += 1
                if loss >= MISTAKE and i < len(played):
                    self._record_mistake(ge, g, i, boards[i], played[i], pvs[i], pvs[i + 1],
                                         loss, before, after, white_mate[i], white_mate[i + 1],
                                         mover_white)
            else:
                opp_losses.append(loss)
                if loss >= BLUNDER: ge.opp_blunders += 1
                elif loss >= MISTAKE: ge.opp_mistakes += 1
                elif loss >= INACCURACY: ge.opp_inaccuracies += 1

        for key in motifs.opening_habits([m.san for m in g.moves], user_white):
            ge.user_causes[key] = ge.user_causes.get(key, 0) + 1

        ge.user_moves = len(user_losses)
        ge.user_cpl = round(sum(user_losses) / len(user_losses), 1) if user_losses else 0.0
        ge.opp_cpl = round(sum(opp_losses) / len(opp_losses), 1) if opp_losses else 0.0

        # Endgame entry: first ply where the board is an endgame.
        board = chess.Board()
        for i, m in enumerate(g.moves):
            try:
                board.push_san(m.san)
            except Exception:
                break
            if _is_endgame_board(board):
                ge.reached_endgame = True
                ge.endgame_entry_ply = i + 1
                # eval at the position after entering the endgame (ply i+1)
                if i + 1 < len(ge.user_eval_curve):
                    ge.endgame_entry_eval = ge.user_eval_curve[i + 1]
                break
        return ge

    @staticmethod
    def _record_mistake(ge: GameEval, g: ParsedGame, i: int, board: chess.Board,
                        mv: chess.Move, best_line: List[chess.Move],
                        reply_line: List[chess.Move], loss: int, before: int, after: int,
                        mate_b: Optional[int], mate_a: Optional[int], mover_white: bool) -> None:
        """Diagnose one user mistake and store its cause and position."""
        sign = 1 if mover_white else -1
        # A daily game's clock runs for days, so it never means time pressure.
        clock = g.moves[i].clock if i < len(g.moves) and not g.is_daily else None
        findings = motifs.diagnose_move(
            board, mv, best_line, reply_line, loss=loss,
            before_mover=before * sign, after_mover=after * sign,
            mate_before=mate_b * sign if mate_b is not None else None,
            mate_after=mate_a * sign if mate_a is not None else None,
            clock=clock, base=g.base or None)
        for f in findings:
            ge.user_causes[f["key"]] = ge.user_causes.get(f["key"], 0) + 1
        best = best_line[0] if best_line and best_line[0] in board.legal_moves else None
        primary = findings[0] if findings else None
        ge.user_mistakes_list.append({
            "ply": i + 1, "fen": board.fen(), "played_uci": mv.uci(),
            "played_san": board.san(mv), "best_uci": best.uci() if best else None,
            "best_san": board.san(best) if best else None, "loss": loss,
            "cause": primary["key"] if primary else None,
            "what": primary["what"] if primary else None,
            "ask": primary["ask"] if primary else None,
        })

    def analyze(self, games: List[ParsedGame],
                should_stop: Callable[[], bool] = lambda: False) -> Dict[str, GameEval]:
        """Return {uuid: GameEval} for up to `max_games` games, using the cache.
        `should_stop` is checked before each uncached game after the first;
        once it's true, the games already in progress finish and the rest are
        left out. A game the engine fails on is skipped; after MAX_TIMEOUTS
        timeouts the rest are left out too, and `gave_up` is set."""
        self.timeouts, self.gave_up = 0, False
        results: Dict[str, GameEval] = {}
        todo: List[ParsedGame] = []
        for g in games[: self.max_games]:
            cp = self._cache_path(g)
            if cp.exists():
                try:
                    results[g.uuid] = GameEval.from_dict(json.loads(cp.read_text()))
                    continue
                except Exception:
                    pass
            todo.append(g)

        if todo:
            # Games are independent, so fan out across single-threaded engine
            # processes — one per core, minus one left for the web server.
            workers = min(len(todo), max(1, _CPUS - 1))
            queue = iter(todo)
            queue_lock = threading.Lock()
            results_lock = threading.Lock()

            def worker():
                engine = None
                try:
                    first = True
                    while (first or not should_stop()) and not self.gave_up:
                        first = False
                        with queue_lock:
                            g = next(queue, None)
                        if g is None:
                            return
                        try:
                            if engine is None:
                                engine = self._open(threads=1, hash_mb=_BULK_HASH_MB)
                            ge = self._eval_game(engine, g)
                        except Exception as e:
                            # Skip the game; the next one gets a new process.
                            if engine is not None:
                                self._stop(engine)
                                engine = None
                            if isinstance(e, TimeoutError):
                                with results_lock:
                                    self.timeouts += 1
                                    self.gave_up = self.timeouts >= MAX_TIMEOUTS
                            continue
                        with results_lock:
                            results[g.uuid] = ge
                        try:
                            self._cache_path(g).write_text(json.dumps(ge.to_dict()))
                        except Exception:
                            pass
                finally:
                    if engine is not None:
                        self._quit(engine)

            threads = [threading.Thread(target=worker, daemon=True)
                       for _ in range(workers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        return results

    # -- single-game deep review ------------------------------------------
    @_counted_review()
    def review_game(self, g: ParsedGame, depth: int = 14,
                    focus_cause: Optional[str] = None) -> Dict:
        """Move-by-move review: best move + line, classification, eval, and
        explanations for the key moves (chess.com 'Game Review' style)."""
        user_white = g.user_color == chess.WHITE
        beginner = bool(g.user_rating) and g.user_rating < BEGINNER_RATING

        # Resolve the played moves to Move objects.
        replay = chess.Board()
        moves: List[chess.Move] = []
        for m in g.moves:
            try:
                mv = replay.parse_san(m.san)
            except Exception:
                break
            moves.append(mv)
            replay.push(mv)
        n = len(moves)

        white_eval: List[int] = []
        white_mate: List[Optional[int]] = []   # signed mate distance, White POV
        best_move: List[Optional[chess.Move]] = []
        pvs: List[List[chess.Move]] = []
        # The engine is taken per position, not per game, so a move being graded
        # waits for one search instead of a whole review.
        known = _review_evals(moves, depth)
        board = chess.Board()
        for i in range(n + 1):
            if board.is_game_over():
                oc = board.outcome()
                white_eval.append(
                    (CLAMP if oc.winner == chess.WHITE else -CLAMP)
                    if (oc and oc.winner is not None) else 0)
                white_mate.append(None)
                best_move.append(None)
                pvs.append([])
            else:
                if i not in known:
                    with self._shared_engine() as engine:
                        # Another request for this game may have searched it meanwhile.
                        if i not in known:
                            info = self._search(engine, board, depth)
                            white_score = info["score"].white()
                            sc = white_score.score(mate_score=CLAMP)
                            known[i] = (int(sc) if sc is not None else 0, white_score.mate(),
                                        " ".join(m.uci() for m in info.get("pv", [])[:6]))
                cp, mate, line = known[i]
                pv = [chess.Move.from_uci(m) for m in line.split()]
                white_eval.append(cp)
                white_mate.append(mate)
                best_move.append(pv[0] if pv else None)
                pvs.append(pv)
            if i < n:
                board.push(moves[i])

        out_moves = []
        counts = {c: 0 for c in
                  ("Brilliant", "Best", "Book", "Excellent", "Good", "Inaccuracy", "Miss",
                   "Mistake", "Blunder")}
        board = chess.Board()
        user_causes: Dict[str, int] = {}
        for i in range(n):
            side_white = (i % 2 == 0)
            before, after = _clamp(white_eval[i]), _clamp(white_eval[i + 1])
            loss = max(0, (before - after) if side_white else (after - before))
            # Evals and mate distances from the moving side's perspective.
            before_mover = before if side_white else -before
            after_mover = after if side_white else -after
            mate_before = (white_mate[i] if side_white else -white_mate[i]) \
                if white_mate[i] is not None else None
            mate_after = (white_mate[i + 1] if side_white else -white_mate[i + 1]) \
                if white_mate[i + 1] is not None else None
            bm = best_move[i]
            played = moves[i]
            played_san = board.san(played)
            best_san = board.san(bm) if bm else None
            is_best = (bm is not None and bm == played)

            # Facts mined from the engine's principal variations.
            signals = {
                "best_is_capture": bool(bm and board.is_capture(bm)),
                "best_is_check": bool(bm and board.gives_check(bm)),
                # Did the engine's best line win material for the mover?
                "best_wins_material": _line_material_swing(board, pvs[i]),
                # Could the mover have forced mate but didn't?
                "best_mates": (mate_before if (mate_before and mate_before > 0
                               and not (mate_after and mate_after > 0)) else None),
            }

            # Engine's principal variation: SAN (for display) plus UCI + the FEN
            # after each move, so the frontend can play the line out on the board.
            lb = board.copy()
            best_line, best_line_uci, best_line_fens = [], [], []
            for mv in pvs[i]:
                try:
                    san = lb.san(mv)
                except Exception:
                    break
                best_line.append(san)
                best_line_uci.append(mv.uci())
                lb.push(mv)
                best_line_fens.append(lb.fen())

            before_board = board.copy()
            board.push(played)  # board now at position i+1
            # The opponent's refutation: does it walk into mate or lose material?
            if mate_after is not None and mate_after < 0:
                signals["allows_mate"] = abs(mate_after)
            opp_pv = pvs[i + 1]
            opp_swing = _line_material_swing(board, opp_pv)   # opponent's perspective
            cap = _first_capture(board, opp_pv)
            # Only claim "wins material" when the eval drop corroborates it; a raw
            # PV count can over-read a mid-combination (recapture beyond horizon).
            if cap and opp_swing >= 1 and opp_swing <= loss / 100 * 1.5 + 1:
                signals["opp_wins"] = (cap[0], cap[1], float(opp_swing))

            cls = classify_move(loss, is_best, i, bool(g.opening_name),
                                before_mover, after_mover)
            is_user = (side_white == user_white)
            pov = chess.WHITE if user_white else chess.BLACK
            played_ex, reply_ex, best_ex = _explain_all(
                before_board, played, bm, pvs[i], pvs[i + 1], pov=pov,
                before_mover=before_mover, after_mover=after_mover,
                mate_before=mate_before, mate_after=mate_after,
                error=cls in ERROR_CLASSES)
            if cls in ("Best", "Excellent") and ideas.is_brilliant(
                    played_ex, loss, before_mover, after_mover):
                cls = "Brilliant"
            counts[cls] = counts.get(cls, 0) + 1
            findings = motifs.diagnose_move(
                before_board, played, pvs[i], pvs[i + 1], loss=loss,
                before_mover=before_mover, after_mover=after_mover,
                mate_before=mate_before, mate_after=mate_after,
                clock=(g.moves[i].clock if is_user and i < len(g.moves)
                       and not g.is_daily else None),
                base=g.base or None, you=is_user)
            reply_san = None
            if pvs[i + 1] and pvs[i + 1][0] in board.legal_moves:
                reply_san = board.san(pvs[i + 1][0])
            mover_name = "You" if is_user else ("White" if side_white else "Black")
            coach = coach_note(cls, before_mover, after_mover, played_san, best_san,
                               findings, reply_san=reply_san, beginner=beginner,
                               you=is_user, mover_name=mover_name,
                               reply_ex=reply_ex, best_ex=best_ex)
            praise = praise_note(cls, before_mover, after_mover, played_san, best_san,
                                 played_ex, beginner=beginner, mover_name=mover_name)
            if is_user:
                for f in findings:
                    user_causes[f["key"]] = user_causes.get(f["key"], 0) + 1
            expl = coach["text"] if coach else praise["text"] if praise else explain_move(
                cls, loss, before_mover, after_mover, played_san, best_san, signals,
                beginner=beginner)
            out_moves.append({
                "ply": i + 1, "move_no": i // 2 + 1, "side": "w" if side_white else "b",
                "san": played_san, "uci": played.uci(), "fen": board.fen(),
                "eval": after, "cpl": loss, "cls": cls, "is_user": is_user,
                "best_san": best_san, "best_uci": bm.uci() if bm else None,
                "best_line": best_line, "best_line_uci": best_line_uci,
                "best_line_fens": best_line_fens, "explanation": expl,
                "coach": coach, "praise": praise,
            })

        user_counts = {c: 0 for c in counts}
        for m in out_moves:
            if m["is_user"]:
                user_counts[m["cls"]] += 1
        # average centipawn loss for the user
        user_losses = [m["cpl"] for m in out_moves if m["is_user"]]
        acpl = round(sum(user_losses) / len(user_losses), 1) if user_losses else 0.0

        return {
            "uuid": g.uuid, "url": g.url, "opening_name": g.opening_name,
            "user_color": "white" if user_white else "black", "result": g.user_result,
            "initial_eval": _clamp(white_eval[0]) if white_eval else 0,
            "moves": out_moves, "summary": user_counts, "acpl": acpl, "depth": depth,
            "beginner": beginner, "user_causes": user_causes,
            "key_moments": select_key_moments(out_moves, focus_cause),
        }

    def grade_move(self, fen: str, uci: str, depth: int = 14, beginner: bool = False) -> Dict:
        """Grade a single candidate move in a position (the practice trainer).

        Evaluates the position, the engine's best move, and the move the player
        chose, then classifies it and writes a short coaching note. Returns
        {"error": ...} instead of raising: for an unreadable position or move,
        for a position the engine can't search (no king, the side not to move
        in check, game already over), for an illegal move, and if the engine
        fails."""
        try:
            board = chess.Board(fen)
        except Exception:
            return {"error": "Could not read that position."}
        # Stockfish can crash on an impossible position, so never send it one.
        reason = position_error(board)
        if reason:
            return {"error": reason, "invalid_position": True}
        if board.is_game_over():
            return {"error": "The game is already over.", "invalid_position": True}

        try:
            move = chess.Move.from_uci(uci)
        except Exception:
            return {"error": "Could not read that move."}
        # Auto-promote to a queen if the player didn't specify a promotion piece.
        if move and move.drop is None and move not in board.legal_moves and len(uci) == 4:
            promo = chess.Move.from_uci(uci + "q")
            if promo in board.legal_moves:
                move = promo
        if move not in board.legal_moves:
            return {"error": "That isn't a legal move here.", "illegal": True}

        mover_white = board.turn == chess.WHITE
        try:
            with self._shared_engine() as engine:
                info = self._search(engine, board, depth)
                before = info["score"].white().score(mate_score=CLAMP) or 0
                pv = list(info.get("pv", []))
                best = pv[0] if pv else None
                best_san = board.san(best) if best else None
                best_uci = best.uci() if best else None
                best_line, lb = [], board.copy()
                for mv in pv[:6]:
                    try:
                        best_line.append(lb.san(mv)); lb.push(mv)
                    except Exception:
                        break
                signals = {
                    "best_is_capture": bool(best and board.is_capture(best)),
                    "best_is_check": bool(best and board.gives_check(best)),
                    "best_wins_material": _line_material_swing(board, pv[:6]),
                }
                played_san = board.san(move)
                mate_before = info["score"].white().mate()
                before_board = board.copy()
                board.push(move)
                info2 = self._search(engine, board, depth)
                after = info2["score"].white().score(mate_score=CLAMP) or 0
                mate_after = info2["score"].white().mate()
                opp_pv = list(info2.get("pv", []))[:6]
        # The shared engine is recreated on the next request.
        except TimeoutError:
            return {"error": TIMEOUT_MESSAGE, "engine_failed": True, "timed_out": True}
        except (self._chess_engine.EngineError, OSError):
            return {"error": "The engine couldn't analyse that position.",
                    "engine_failed": True}

        before_c, after_c = _clamp(before), _clamp(after)
        loss = max(0, (before_c - after_c) if mover_white else (after_c - before_c))
        before_mover = before_c if mover_white else -before_c
        after_mover = after_c if mover_white else -after_c
        is_best = (best is not None and move == best)

        # Consequence of the player's move: mate allowed / material lost.
        mate_mover = (mate_after if mover_white else -mate_after) \
            if mate_after is not None else None
        if mate_mover is not None and mate_mover < 0:
            signals["allows_mate"] = abs(mate_mover)
        cap = _first_capture(board, opp_pv)
        opp_swing = _line_material_swing(board, opp_pv)
        if cap and opp_swing >= 1 and opp_swing <= loss / 100 * 1.5 + 1:
            signals["opp_wins"] = (cap[0], cap[1], float(opp_swing))

        cls = classify_move(loss, is_best, 99, False, before_mover, after_mover)
        mate_b_mover = (mate_before if mover_white else -mate_before) \
            if mate_before is not None else None
        pov = chess.WHITE if mover_white else chess.BLACK
        played_ex, reply_ex, best_ex = _explain_all(
            before_board, move, best, pv[:6], opp_pv, pov=pov,
            before_mover=before_mover, after_mover=after_mover,
            mate_before=mate_b_mover, mate_after=mate_mover,
            error=cls in ERROR_CLASSES)
        if cls in ("Best", "Excellent") and ideas.is_brilliant(
                played_ex, loss, before_mover, after_mover):
            cls = "Brilliant"
        findings = motifs.diagnose_move(
            before_board, move, pv[:6], opp_pv, loss=loss,
            before_mover=before_mover, after_mover=after_mover,
            mate_before=mate_b_mover, mate_after=mate_mover)
        reply_san = before_board.copy(stack=False)
        reply_san.push(move)
        reply_san = reply_san.san(opp_pv[0]) if opp_pv and opp_pv[0] in reply_san.legal_moves else None
        coach = coach_note(cls, before_mover, after_mover, played_san, best_san, findings,
                           reply_san=reply_san, beginner=beginner,
                           reply_ex=reply_ex, best_ex=best_ex)
        praise = praise_note(cls, before_mover, after_mover, played_san, best_san,
                             played_ex, beginner=beginner)
        comment = coach["text"] if coach else praise["text"] if praise else explain_move(
            cls, loss, before_mover, after_mover, played_san, best_san, signals)
        if not comment:
            comment = {
                "Best": f"{played_san} is the engine's top choice — excellent.",
                "Excellent": f"{played_san} is excellent, right in line with the engine.",
                "Good": f"{played_san} is a solid, principled move.",
                "Book": f"{played_san} is a fine developing move.",
            }.get(cls, f"{played_san} keeps the game roughly level.")

        return {
            "cls": cls, "loss": loss, "is_best": is_best,
            "played_san": played_san, "played_uci": move.uci(),
            "best_san": best_san, "best_uci": best_uci, "best_line": best_line,
            "eval_before": before_mover, "eval_after": after_mover,
            "comment": comment, "coach": coach, "praise": praise, "depth": depth,
        }
