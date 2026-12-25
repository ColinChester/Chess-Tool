"""Chess Stats — local web dashboard.

Run:  uvicorn app:app --reload   (or: python app.py)
Open: http://127.0.0.1:8000
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Annotated, Dict, List, Literal, Optional, Type, TypeVar

import chess
import chess.engine
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.requests import ClientDisconnect

from chessstats import __version__
from chessstats import profile as player_profile
from chessstats import progress
from chessstats import ratelimit
from chessstats.analysis import analyze
from chessstats.bulk import BulkQueue, DeepQueueFull, VisitorQueueFull
from chessstats.cache import BoundedTTLCache
from chessstats.chesscom import ChessComClient, ChessComError, ChessComSlow
from chessstats.details import build_details, enrich_tips
from chessstats.engine import TIMEOUT_MESSAGE, EngineAnalyzer, review_running
from chessstats.motifs import CAUSES
from chessstats.pgn import ParsedGame, parse_game
from chessstats.positions import position_error as _fen_error
from chessstats.practice import DRILLS, GUIDE

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Chess Stats", version=__version__)
log = logging.getLogger("chessstats.app")
client = ChessComClient()


def _env_int(name: str, default: int, lo: int = 1) -> int:
    try:
        return max(lo, int(os.environ.get(name, default)))
    except ValueError:
        return default


# How many recent games to pre-warm with the engine in the background, and the
# Stockfish search depths. Lower them on a small host (see render.yaml).
WARM_THRESHOLD = _env_int("WARM_THRESHOLD", 40)
ENGINE_DEPTH = min(20, max(6, _env_int("ENGINE_DEPTH", 12)))
REVIEW_DEPTH = min(20, max(8, _env_int("REVIEW_DEPTH", 14)))
# Deepest search a request may ask for with ?depth=.
MAX_DEPTH = min(20, max(8, _env_int("MAX_DEPTH", 20)))


def _search_depth(requested: Optional[int], default: int) -> int:
    """The depth to search: what the caller asked for, else `default`, and
    never more than MAX_DEPTH. Clamped rather than rejected, so a link or
    script written for one server also works on a smaller one; responses say
    which depth was used."""
    return min(default if requested is None else requested, MAX_DEPTH)


# Per-client request budgets (see chessstats/ratelimit.py), so one visitor
# can't keep Stockfish or the chess.com client busy for everyone else.
RATE_LIMITER = ratelimit.RateLimiter(ratelimit.limits_from_env())
TRUSTED_PROXIES = ratelimit.trusted_proxies_from_env()


def _visitor(request: Request) -> str:
    """The address that rate limits and the Deep queue count a request against."""
    return ratelimit.client_ip(request.client.host if request.client else None,
                               request.headers.get("x-forwarded-for"), TRUSTED_PROXIES)


@app.middleware("http")
async def rate_limit(request, call_next):
    group = ratelimit.group_for(request.url.path)
    if group is not None:
        allowed, retry = RATE_LIMITER.check(_visitor(request), group)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": f"Too many requests. Please wait {retry} seconds "
                                   "and try again."},
                headers={"Retry-After": str(retry)},
            )
    return await call_next(request)


# In-process caches, capped so a public deployment can't grow memory without
# bound as more usernames are looked up. Least recently used entries go first.
REPORT_CACHE_MAX = _env_int("REPORT_CACHE_MAX", 100)
GAMES_CACHE_MAX = _env_int("GAMES_CACHE_MAX", 50)
GAMES_CACHE_GAMES = _env_int("GAMES_CACHE_GAMES", 3000)
# How many bulk engine jobs (Deep reports and warm runs together) may run at
# once. At most DEEP_QUEUE_MAX extra Deep jobs wait, DEEP_QUEUE_PER_VISITOR of
# them for the same visitor, with at most WARM_QUEUE_MAX warm runs behind them.
DEEP_JOB_WORKERS = _env_int("DEEP_JOB_WORKERS", 1)
DEEP_QUEUE_MAX = _env_int("DEEP_QUEUE_MAX", 8)
DEEP_QUEUE_PER_VISITOR = _env_int("DEEP_QUEUE_PER_VISITOR", 4)
WARM_QUEUE_MAX = _env_int("WARM_QUEUE_MAX", 4, lo=0)

# Finished reports, so repeated dashboard loads don't re-hit the API.
_CACHE: BoundedTTLCache[dict] = BoundedTTLCache(REPORT_CACHE_MAX, ttl=600)

# Recently-fetched raw games per user, so /api/review and the warmer can find a
# game's PGN without re-hitting chess.com. Value: ({uuid: raw}, [parsed]), with
# only the first WARM_THRESHOLD parsed. A raw game takes about 6 KB, a parsed one 20.
_GAMES: BoundedTTLCache[tuple] = BoundedTTLCache(
    GAMES_CACHE_MAX, ttl=1800, max_weight=GAMES_CACHE_GAMES, weigh=lambda entry: len(entry[0]))

# Background Deep report jobs, keyed by job id. Value: a status dict. Jobs that
# are waiting or running are kept in _ACTIVE_JOBS, which the queue's limits keep
# small, so they can't expire or be evicted. Finished ones move to _JOBS.
_ACTIVE_JOBS: Dict[str, dict] = {}
_JOBS: BoundedTTLCache[dict] = BoundedTTLCache(REPORT_CACHE_MAX, ttl=1800)
_JOBS_LOCK = threading.Lock()
_BULK = BulkQueue(slots=DEEP_JOB_WORKERS, max_waiting_warm=WARM_QUEUE_MAX,
                  max_waiting_deep=DEEP_QUEUE_MAX,
                  max_deep_per_visitor=DEEP_QUEUE_PER_VISITOR)

# Job ids given to refused Deep requests, and what /api/deep-job says for them.
# They are fixed, so a refusal is never stored.
_REFUSED_JOBS = {
    "busy": "Deep analysis is busy with other requests. Please try again in a few minutes.",
    "busy-visitor": "You already have Deep analysis waiting. Please try again when it "
                    "has finished.",
}

# Background pre-warming: username -> "queued" or "running".
_WARM_LOCK = threading.Lock()
_WARMING: Dict[str, str] = {}


def _warm_async(username: str, parsed: List[ParsedGame]) -> None:
    """Fill the engine cache for a user's recent games in a background thread,
    regardless of whether the deep pass was requested. Cheap if already cached.

    Only an optimisation, so it's skipped when too many runs are waiting or a
    game review is running, and a run stops after the game in progress when a
    Deep job needs its slot or someone opens a review."""
    if EngineAnalyzer.create() is None:
        return
    uname = username.lower()
    with _WARM_LOCK:
        if uname in _WARMING:
            return
        _WARMING[uname] = "queued"

    def forget():
        with _WARM_LOCK:
            _WARMING.pop(uname, None)

    def run():
        with _WARM_LOCK:
            _WARMING[uname] = "running"
        try:
            analyzer = EngineAnalyzer.create(depth=ENGINE_DEPTH, max_games=WARM_THRESHOLD)
            # Checked here too, because analyze() always does its first game.
            if analyzer is not None and not review_running():
                analyzer.analyze(
                    parsed, should_stop=lambda: _BULK.deep_waiting() or review_running())
        except Exception:
            log.exception("Background warm run failed")
        finally:
            forget()

    try:
        accepted = _BULK.submit_warm(run)
    except RuntimeError:        # no thread available
        accepted = False
    if not accepted:
        forget()


_ASSET_RE = re.compile(r'(/static/([\w.-]+\.(?:css|js)))(\?v=[\w.-]*)?"')


def _asset_version(name: str) -> str:
    """Short content hash of a static file, so its URL changes whenever it does."""
    try:
        return hashlib.sha1((STATIC_DIR / name).read_bytes()).hexdigest()[:10]
    except OSError:
        return __version__


@app.get("/")
def index():
    """index.html with each local CSS/JS URL stamped with its content hash, and
    <meta name="progress-store"> saying who keeps players' progress ("server"
    or "browser"), so the page knows before any report has run.

    Browsers (Firefox especially) cache static files heuristically, so a
    hand-bumped ?v= is easy to forget and leaves new JS running against an old
    stylesheet. Stamping the hash at serve time makes every change a new URL,
    and no-cache on the page makes the browser check for a new one each visit."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = _ASSET_RE.sub(lambda m: f'{m.group(1)}?v={_asset_version(m.group(2))}"', html)
    store = f'<meta name="progress-store" content="{player_profile.progress_store()}" />'
    html = html.replace("</head>", f"  {store}\n</head>", 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


# Most recent games a report may request; /api/review re-fetches at most this
# many on a cache miss so older games from a 120- or 200-game report stay reachable.
MAX_REPORT_GAMES = 300


@app.get("/api/report")
def report(
    request: Request,
    username: str = Query(..., min_length=1),
    limit: int = Query(60, ge=5, le=MAX_REPORT_GAMES),
    time_class: Optional[str] = Query(None, description="comma list: blitz,rapid,..."),
    engine: bool = Query(False, description="run optional Stockfish deep pass"),
):
    username = username.strip().lstrip("@")
    classes = [c.strip() for c in time_class.split(",")] if time_class else None
    cache_key = f"{username.lower()}|{limit}|{time_class}|{engine}"

    now = time.time()
    hit = _CACHE.get(cache_key)
    if hit is not None:
        return hit

    try:
        profile = client.profile(username)
        try:
            stats = client.stats(username)
        except ChessComError:
            stats = {}
        raw_games = client.recent_games(username, limit=limit, time_classes=classes)
    except ChessComError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ChessComSlow as e:
        raise HTTPException(status_code=504, detail=str(e))
    except Exception as e:  # network etc.
        raise HTTPException(status_code=502, detail=f"chess.com request failed: {e}")

    parsed = []
    for g in raw_games:
        try:
            pg = parse_game(g, username)
            if pg:
                parsed.append(pg)
        except Exception:
            continue

    searched_back_to = getattr(raw_games, "searched_back_to", None)
    if not parsed:
        detail = f"No analyzable standard-chess games found for '{username}'."
        if searched_back_to:
            detail += (f" The search only went back to {searched_back_to}, because this "
                       "account has so many games.")
        raise HTTPException(status_code=404, detail=detail)

    # Remember the raw games so the review endpoint can fetch a PGN cheaply.
    _GAMES.set(username.lower(), ({g.get("uuid", ""): g for g in raw_games},
                                  parsed[:WARM_THRESHOLD]))

    ctx = {"username": username, "profile": profile, "stats": stats,
           "parsed": parsed, "limit": limit, "classes": classes,
           "searched_back_to": searched_back_to}

    # Deep pass: run Stockfish when requested and available (cached per game).
    # If every game is already cached this is instant, so answer directly.
    # Otherwise hand the work to a background job and return the statistical
    # report now; the page polls /api/deep-job and swaps in the deep result.
    if engine:
        analyzer = EngineAnalyzer.create(depth=ENGINE_DEPTH, max_games=min(limit, WARM_THRESHOLD))
        if analyzer is not None:
            todo = parsed[: analyzer.max_games]
            if all(analyzer._cache_path(g).exists() for g in todo):
                result = _build_report(ctx, analyzer.analyze(parsed), now)
                _CACHE.set(cache_key, result)
                return result
            try:
                job = _start_deep_job(cache_key, analyzer, ctx, _visitor(request))
            except DeepQueueFull as e:
                result = _build_report(ctx, {}, now)
                result["meta"]["deep"] = _refused_view(e)
                return result       # not cached, so the next load asks again
            result = _build_report(ctx, {}, now)
            deep = _job_view(job, include_result=False)
            if deep["status"] == "done":    # finished meanwhile; the page won't poll
                return job["result"]
            result["meta"]["deep"] = deep
            # Not cached: the next load should pick up the finished deep report.
            return result

    result = _build_report(ctx, {}, now)

    # Always pre-warm the engine cache in the background (even if Deep is off),
    # so a later deep analysis returns quickly.
    _warm_async(username, parsed)

    _CACHE.set(cache_key, result)
    return result


def _build_report(ctx: dict, evals: dict, now: float) -> dict:
    """Assemble the full report payload from fetched data and engine evals."""
    parsed = ctx["parsed"]
    profile = ctx["profile"]
    username = ctx["username"]
    result = analyze(parsed, evals=evals)
    result["details"] = build_details(parsed, evals)
    result["tips"] = enrich_tips(result["tips"], result["skills"],
                                 result["overall"], result["details"])
    result["games"] = _games_list(parsed)
    result["focus_habit"] = _update_profile(username, parsed, evals)
    if player_profile.progress_store() == "browser":
        result["progress_facts"] = _progress_facts(username, parsed, evals)
    result["player"] = {
        "username": profile.get("username", username),
        "name": profile.get("name"),
        "avatar": profile.get("avatar"),
        "url": profile.get("url"),
        "country": profile.get("country", "").rsplit("/", 1)[-1],
        "title": profile.get("title"),
        "ratings": _extract_ratings(ctx["stats"]),
    }
    result["meta"] = {
        "games_analyzed": len(parsed),
        "engine_games": len(evals),
        "requested_limit": ctx["limit"],
        "searched_back_to": ctx.get("searched_back_to"),
        "time_class_filter": ctx["classes"],
        "engine_available": EngineAnalyzer.create() is not None,
        "generated_at": int(now),
    }
    return result


def _update_profile(username: str, parsed: List[ParsedGame], evals: dict) -> Optional[dict]:
    """Record this report's engine findings in the player's profile (cause
    counts per game, and each mistake as a trainer card) and return their
    current focus habit. None without engine data or with profiles off; a
    profile problem is logged and never breaks the report."""
    if not evals or not player_profile.enabled():
        return None
    try:
        player_profile.record_games(username, parsed, evals)
        mistakes = [m for ev in evals.values()
                    for m in (getattr(ev, "user_mistakes_list", None) or [])]
        player_profile.add_cards(username, mistakes)
        return player_profile.focus_habit(username)
    except Exception:
        log.exception("Could not update the player profile for %s", username)
        return None


def _progress_facts(username: str, parsed: List[ParsedGame], evals: dict) -> Optional[dict]:
    """What the page saves from this report when the browser keeps progress.
    This goes into the shared report cache, so it must only hold facts about
    public games, never anything a visitor sent. None without engine data; a
    problem is logged and never breaks the report."""
    if not evals:
        return None
    try:
        return progress.report_facts(parsed, evals)
    except Exception:
        log.exception("Could not collect progress facts for %s", username)
        return None


def _start_deep_job(cache_key: str, analyzer: EngineAnalyzer, ctx: dict,
                    visitor: str = "") -> dict:
    """Start (or join) the background Deep job for this report key. Raises
    DeepQueueFull, leaving no trace of the job, if it can't be queued."""
    job_id = hashlib.sha1(cache_key.encode()).hexdigest()[:16]
    job = {"id": job_id, "status": "queued", "analyzer": analyzer,
           "games": ctx["parsed"][: analyzer.max_games],
           "result": None, "error": None}

    def finish(status: str) -> None:
        with _JOBS_LOCK:
            job["status"] = status
            _JOBS.set(job_id, job)
            _ACTIVE_JOBS.pop(job_id, None)

    def run():
        job["status"] = "running"
        try:
            evals = analyzer.analyze(ctx["parsed"])
            if not evals:
                raise RuntimeError("Stockfish stopped responding. Please try again later."
                                   if analyzer.timeouts else
                                   "Stockfish couldn't analyse any of these games.")
            result = _build_report(ctx, evals, time.time())
            # Cut short by a hanging engine: show it, but let the next load retry.
            if not analyzer.gave_up:
                _CACHE.set(cache_key, result)
            job["result"] = result
            finish("done")
        except BaseException as e:      # never leave the page polling "running"
            job["error"] = f"Deep analysis failed: {e}"
            finish("error")

    # Submitted under the lock, so nobody can join a job that is then refused.
    with _JOBS_LOCK:
        active = _ACTIVE_JOBS.get(job_id)
        if active is not None:
            return active
        try:
            _BULK.submit_deep(run, visitor)
            _ACTIVE_JOBS[job_id] = job
        except RuntimeError as e:       # no thread available
            job["error"] = f"Deep analysis failed: {e}"
            job["status"] = "error"
            _JOBS.set(job_id, job)
    return job


def _refused_view(refusal: DeepQueueFull) -> dict:
    """`meta.deep` for a Deep request that was refused. The status is "queued"
    because of how the page works: it shows that as "queued behind other
    requests", then polls the job id and shows the error it gets. Any other
    status would first be shown as a running analysis."""
    job_id = "busy-visitor" if isinstance(refusal, VisitorQueueFull) else "busy"
    return {"job": job_id, "status": "queued", "busy": True,
            "error": _REFUSED_JOBS[job_id]}


def _job_view(job: dict, include_result: bool = True) -> dict:
    """Public, JSON-safe view of a Deep job (progress and, when done, result)."""
    games = job["games"]
    analyzer = job["analyzer"]
    view = {
        "job": job["id"],
        "status": job["status"],
        "total": len(games),
        "cached": sum(1 for g in games if analyzer._cache_path(g).exists()),
    }
    if job["error"]:
        view["error"] = job["error"]
    if include_result and job["status"] == "done":
        view["result"] = job["result"]
    return view


@app.get("/api/deep-job")
def deep_job(job: str = Query(..., min_length=1, max_length=64)):
    """Progress of a background Deep report; includes the report once done."""
    if job in _REFUSED_JOBS:
        return {"job": job, "status": "error", "error": _REFUSED_JOBS[job]}
    with _JOBS_LOCK:
        entry = _ACTIVE_JOBS.get(job) or _JOBS.get(job)
    if entry is None:
        raise HTTPException(status_code=404,
                            detail="That deep analysis has expired. Please re-run Analyze.")
    return _job_view(entry)


def _games_list(parsed: List[ParsedGame]) -> List[dict]:
    """Compact per-game rows for the 'recent games' list / review picker."""
    rows = []
    for g in sorted(parsed, key=lambda x: x.end_time, reverse=True):
        rows.append({
            "uuid": g.uuid, "url": g.url, "end_time": g.end_time,
            "time_class": g.time_class, "opening_name": g.opening_name or "—",
            "color": "white" if g.user_color else "black",
            "result": g.user_result, "user_rating": g.user_rating,
            "opp_rating": g.opp_rating, "plies": g.total_plies,
        })
    return rows


@app.get("/api/engine-status")
def engine_status(username: str = Query(..., min_length=1)):
    """How many of the user's recent games are already engine-analyzed (cached).

    `state` is "unavailable" (no Stockfish), "ready" (every game cached),
    "running", "queued", or "idle" (nothing is going to happen: the run was
    skipped, interrupted or failed, or the user is unknown).

    The page shows "Analyzing games in the background" whenever `available` is
    true and games are missing, so `available` is only true when there is
    progress to show: "running" or "ready"."""
    uname = username.strip().lstrip("@").lower()
    entry = _GAMES.get(uname)
    analyzer = EngineAnalyzer.create(depth=ENGINE_DEPTH, max_games=WARM_THRESHOLD)
    # Read before counting, so a run that ends in between can't look idle
    # while its last games are missing from the count.
    state = _WARMING.get(uname, "idle")
    parsed = entry[1][:WARM_THRESHOLD] if entry and analyzer else []
    cached = sum(1 for g in parsed if analyzer._cache_path(g).exists())
    if analyzer is None:
        state = "unavailable"
    elif parsed and cached == len(parsed):
        state = "ready"
    return {"available": state in ("running", "ready"), "state": state,
            "warming": state == "running", "total": len(parsed), "cached": cached}


@app.get("/api/review")
def review(
    username: str = Query(..., min_length=1),
    uuid: str = Query(..., min_length=1),
    depth: Optional[int] = Query(None, ge=8, le=20),
    focus: Optional[str] = Query(None, max_length=40,
                                 description="cause key of the player's focus habit"),
    time_class: Optional[str] = Query(None, max_length=100,
                                      description="the report's filter: blitz,rapid,..."),
):
    """Move-by-move engine review of a single game."""
    uname = username.strip().lstrip("@").lower()
    analyzer = EngineAnalyzer.create()
    if analyzer is None:
        raise HTTPException(status_code=503,
                            detail="Stockfish is not installed; game review is unavailable.")

    raw = None
    entry = _GAMES.get(uname)
    if entry and uuid in entry[0]:
        raw = entry[0][uuid]
    if raw is None:
        # Fallback: re-fetch the user's recent games and look for this uuid. With the
        # report's filter, since a filtered report reaches further back in time.
        classes = [c.strip() for c in time_class.split(",")] if time_class else None
        try:
            for g in client.recent_games(uname, limit=MAX_REPORT_GAMES, time_classes=classes,
                                         until_uuid=uuid):
                if g.get("uuid") == uuid:
                    raw = g
                    break
        except ChessComError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except ChessComSlow as e:
            raise HTTPException(status_code=504, detail=str(e))
        except Exception as e:  # network etc.
            raise HTTPException(status_code=502, detail=f"chess.com request failed: {e}")
    if raw is None:
        raise HTTPException(status_code=404, detail="Game not found for this user.")

    pg = parse_game(raw, uname)
    if pg is None:
        raise HTTPException(status_code=422, detail="Could not parse that game.")
    try:
        review = analyzer.review_game(pg, depth=_search_depth(depth, REVIEW_DEPTH),
                                      focus_cause=focus)
    except TimeoutError:
        raise HTTPException(status_code=503, detail=TIMEOUT_MESSAGE)
    except (chess.engine.EngineError, OSError):
        log.exception("Game review failed")
        raise HTTPException(status_code=503,
                            detail="The engine couldn't analyse that game. Please try again.")
    review["white"] = raw.get("white", {})
    review["black"] = raw.get("black", {})
    review["time_class"] = raw.get("time_class")
    return review


@app.get("/api/practice")
def practice():
    """Curated early/mid-game guide + drill positions (no account needed)."""
    return {
        "guide": GUIDE,
        "drills": DRILLS,
        "engine_available": EngineAnalyzer.create() is not None,
    }


@app.get("/api/practice/grade")
def practice_grade(
    fen: str = Query(..., min_length=10),
    move: str = Query(..., min_length=4, max_length=5, description="UCI, e.g. e2e4"),
    depth: Optional[int] = Query(None, ge=8, le=20),
    beginner: bool = Query(False, description="describe evals in words, not numbers"),
):
    """Grade a single move the player chose in a practice position."""
    analyzer = EngineAnalyzer.create()
    if analyzer is None:
        raise HTTPException(status_code=503,
                            detail="Stockfish is not installed; drills are unavailable.")
    depth = _search_depth(depth, REVIEW_DEPTH)
    result = analyzer.grade_move(fen, move, depth=depth, beginner=beginner)
    if result.get("error"):
        if result.get("engine_failed"):
            code = 503
        elif result.get("illegal") or result.get("invalid_position"):
            code = 422
        else:
            code = 400
        raise HTTPException(status_code=code, detail=result["error"])
    result["depth"] = depth
    return result


# Grades that count as solving a trainer card when Stockfish judges the move.
GOOD_CLASSES = ("Brilliant", "Best", "Excellent", "Good", "Book")
CRASH_MESSAGE = ("Stockfish stopped before it could check that move, so your answer wasn't "
                 "counted. Please try again.")
USERNAME_RE = r"^@?[A-Za-z0-9_-]{1,50}$"
UCI_RE = r"^[a-h][1-8][a-h][1-8][qrbn]?$"


def _profile_user(username: str) -> str:
    return username.strip().lstrip("@").lower()


@app.get("/api/trainer/due")
def trainer_due(
    username: str = Query(..., min_length=1, max_length=51, pattern=USERNAME_RE),
    limit: int = Query(10, ge=1, le=50),
):
    """The player's own mistakes that are due for review, focus habit first."""
    if not player_profile.enabled():
        return {"cards": [], "focus": None, "enabled": False}
    uname = _profile_user(username)
    cards = player_profile.due_cards(uname, limit=limit)
    return {
        "cards": [player_profile.card_view(c) for c in cards],
        "focus": player_profile.current_habit_key(uname),
        "enabled": True,
    }


class TrainerAnswer(BaseModel):
    username: str = Field(..., min_length=1, max_length=51, pattern=USERNAME_RE)
    card_id: str = Field(..., pattern=r"^[0-9a-f]{40}$")
    uci: str = Field(..., pattern=UCI_RE)


def _read_move(uci: str) -> chess.Move:
    """A move that matches UCI_RE, or a null move (never legal) for one such as
    "a1a1", which python-chess refuses to read."""
    try:
        return chess.Move.from_uci(uci)
    except ValueError:
        return chess.Move.null()


def _grade_card(card: dict, uci: str) -> dict:
    """Grade a move for a mistake card (`fen`, `best_uci`, `best_san`, `what`):
    the part of the reply that doesn't depend on its schedule. The card's own
    engine move always counts. With Stockfish so does any move graded Good or
    better. Raises 422 for an illegal move and 503 if Stockfish fails."""
    board = chess.Board(card["fen"])
    mv = _read_move(uci)
    if mv not in board.legal_moves and len(uci) == 4:
        promo = _read_move(uci + "q")
        if promo in board.legal_moves:
            mv = promo
    if mv not in board.legal_moves:
        raise HTTPException(status_code=422, detail="That isn't a legal move here.")

    out = {"played_san": board.san(mv), "best_san": card["best_san"],
           "best_uci": card["best_uci"], "what": card["what"], "graded_by": "answer"}
    is_answer = mv.uci() == card["best_uci"]
    analyzer = EngineAnalyzer.create()
    graded = analyzer.grade_move(card["fen"], mv.uci(),
                                 depth=_search_depth(None, REVIEW_DEPTH)) if analyzer else None
    if graded and graded.get("engine_failed") and not is_answer:
        # The move may well be good, so don't count it as a miss.
        raise HTTPException(status_code=503, detail=TIMEOUT_MESSAGE if graded.get("timed_out")
                            else CRASH_MESSAGE)
    good = bool(graded) and graded.get("cls") in GOOD_CLASSES
    # The card's move comes from the report's search, which is shallower than
    # this one, so the two can disagree. The card told the player this move was
    # the answer, so it counts, and this search's criticism of it is left out.
    if graded and not graded.get("error") and (good or not is_answer):
        correct = good
        out.update(cls=graded["cls"], comment=graded["comment"], coach=graded["coach"],
                   graded_by="engine")
    else:
        correct = is_answer
    out["correct"] = correct
    return out


Body = TypeVar("Body", bound=BaseModel)


async def _read_body(request: Request, limit: int) -> bytes:
    """The request body, refused as soon as it passes `limit` bytes. It is
    counted as it arrives, because Content-Length can be missing or wrong."""
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise HTTPException(status_code=413, detail="That request is too large.")
            body += chunk
    except ClientDisconnect:
        raise HTTPException(status_code=400, detail="The request was cut short.")
    return bytes(body)


def _parse_body(model: Type[Body], raw: bytes) -> Body:
    """`raw` as a `model`, or a 422 that names the first bad field. The usual
    reply lists every error with its input, which can be far bigger than the
    request."""
    try:
        return model.model_validate_json(raw)
    except ValidationError as e:
        first = e.errors(include_url=False, include_input=False, include_context=False)[0]
        # Names from our own models and list positions, not keys the page sent.
        where = ".".join(str(p) for p in first["loc"][:3])
        raise HTTPException(status_code=422,
                            detail=f"Bad progress data{f' in {where}' if where else ''}.")


TRAINER_BODY_MAX = 4 * 1024         # bytes


async def _trainer_body(request: Request) -> bytes:
    if not player_profile.enabled():
        raise HTTPException(status_code=503, detail="Player profiles are turned off on this server.")
    return await _read_body(request, TRAINER_BODY_MAX)


@app.post("/api/trainer/answer")
def trainer_answer(raw: bytes = Depends(_trainer_body)):
    """Grade a move for one trainer card and reschedule it. The engine move
    stored with the card always counts. With Stockfish so does any move graded
    Good or better."""
    body = _parse_body(TrainerAnswer, raw)
    uname = _profile_user(body.username)
    card = player_profile.get_card(uname, body.card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="No such card for this player.")

    out = _grade_card(card, body.uci)
    now = time.time()
    updated = player_profile.answer_card(uname, body.card_id, out["correct"], now=now)
    due = updated["due_at"] if updated else None
    out.update(level=updated["level"] if updated else None,
               retired=due is None,
               next_due_days=None if due is None else round((due - now) / 86400, 3))
    return out


# --------------------------------------------------------------------------
# Progress kept in the visitor's browser (PROGRESS_STORE=browser)
# --------------------------------------------------------------------------
# These routes apply the rules in chessstats/progress.py to what the page sends
# and return the result. They store and log nothing.

PROGRESS_BODY_MAX = 512 * 1024      # bytes
PROGRESS_MAX_GAMES = 1000
PROGRESS_MAX_HABITS = 500

UnixTime = Annotated[float, Field(ge=0, le=1e11, allow_inf_nan=False)]


async def _limited_body(request: Request) -> bytes:
    if player_profile.progress_store() != "browser":
        raise HTTPException(status_code=503, detail="This server keeps progress itself.")
    return await _read_body(request, PROGRESS_BODY_MAX)


class _Record(BaseModel):
    # Strict: "5" isn't a number. Extra fields, such as updated_at, are ignored,
    # so the page can send its records as they are.
    model_config = ConfigDict(strict=True)


class ProgressGame(_Record):
    uuid: str = Field(..., min_length=1, max_length=100)
    end_time: int = Field(..., ge=0, le=10 ** 11)
    causes: Dict[Literal[tuple(CAUSES)], Annotated[int, Field(ge=0, le=1000)]] = Field(
        ..., max_length=len(CAUSES))


class ProgressHabit(_Record):
    habit_key: Literal[tuple(CAUSES)]
    started_at: UnixTime
    baseline_per_game: float = Field(..., ge=0, le=1000, allow_inf_nan=False)
    status: Literal["active", "graduated"]
    graduated_at: Optional[UnixTime] = None

    @model_validator(mode="after")
    def _graduated_has_a_time(self):
        if (self.status == "graduated") != (self.graduated_at is not None):
            raise ValueError("graduated_at goes with status graduated")
        return self


class ProgressFocus(_Record):
    games: List[ProgressGame] = Field(..., max_length=PROGRESS_MAX_GAMES)
    habits: List[ProgressHabit] = Field(default=[], max_length=PROGRESS_MAX_HABITS)


@app.post("/api/progress/focus")
def progress_focus(raw: bytes = Depends(_limited_body)):
    """The focus habit for a visitor's saved games and habits, and the habit
    records to save because they changed."""
    body = _parse_body(ProgressFocus, raw)
    games = {g.uuid: g.model_dump() for g in body.games}
    # Browsers have no row number, so the start time says which habit is newest.
    habits = sorted((h.model_dump() for h in body.habits),
                    key=lambda h: (h["started_at"], h["habit_key"]))
    view, changed = progress.focus(list(games.values()), habits, time.time(),
                                   partial=len(games) >= PROGRESS_MAX_GAMES)
    return {"focus_habit": view, "changed_habits": changed}


class ProgressCard(_Record):
    card_id: str = Field(..., pattern=r"^[0-9a-f]{40}$")
    fen: str = Field(..., min_length=10, max_length=100)
    best_uci: str = Field(..., pattern=UCI_RE)
    what: Optional[str] = Field(None, max_length=2000)
    level: int = Field(..., ge=0, le=len(progress.SCHEDULE_DAYS))


class ProgressAnswer(_Record):
    card: ProgressCard
    uci: str = Field(..., pattern=UCI_RE)


@app.post("/api/progress/answer")
def progress_answer(raw: bytes = Depends(_limited_body)):
    """Grade a move for one mistake card the page sent, and say when the card
    comes back. The reply is /api/trainer/answer's plus `delay_seconds`."""
    body = _parse_body(ProgressAnswer, raw)
    card = body.card.model_dump()
    try:
        board = chess.Board(card["fen"])
    except ValueError:
        raise HTTPException(status_code=422, detail="Could not read that position.")
    reason = _fen_error(board)
    if reason:
        raise HTTPException(status_code=422, detail=reason)
    if board.is_game_over():
        raise HTTPException(status_code=409, detail="The game is already over.")
    best = _read_move(card["best_uci"])
    if best not in board.legal_moves:
        raise HTTPException(status_code=422, detail="That card's best move isn't legal.")

    out = _grade_card({**card, "best_san": board.san(best)}, body.uci)
    level, delay = progress.next_schedule(card["level"], out["correct"], 0)
    out.update(level=level, retired=delay is None, delay_seconds=delay,
               next_due_days=None if delay is None else round(delay / 86400, 3))
    return out


def _game_over_info(board: chess.Board) -> Optional[dict]:
    """{"reason", "winner", "text"} if the game is over at `board`, else None."""
    outcome = board.outcome()
    if outcome is None:
        return None
    reason = outcome.termination.name.replace("_", " ").lower()
    winner = None if outcome.winner is None else \
        ("white" if outcome.winner == chess.WHITE else "black")
    text = (f"Checkmate — {winner.capitalize()} wins!" if winner
            else f"Draw by {reason}.")
    return {"reason": reason, "winner": winner, "text": text}


@app.get("/api/board/validate")
def board_validate(fen: str = Query(..., min_length=10)):
    """Check that a manually set-up position is playable (the sandbox board)."""
    try:
        board = chess.Board(fen)
    except Exception:
        return {"valid": False, "reason": "Could not read that FEN."}
    reason = _fen_error(board)
    if reason:
        return {"valid": False, "reason": reason}
    return {
        "valid": True,
        "turn": "white" if board.turn == chess.WHITE else "black",
        "game_over": _game_over_info(board),
        "engine_available": EngineAnalyzer.create() is not None,
    }


@app.get("/api/board/legal")
def board_legal(fen: str = Query(..., min_length=10)):
    """Legal moves in a position, for the move-hint dots on every board.

    Moves are from+to squares only (promotions collapse to one entry, since the
    boards auto-queen). `check` names the king's square when the side to move
    is in check, so the board can mark it."""
    try:
        board = chess.Board(fen)
    except Exception:
        raise HTTPException(status_code=422, detail="Could not read that position.")
    if _fen_error(board):
        return {"moves": [], "check": None}
    moves = sorted({m.uci()[:4] for m in board.legal_moves})
    king = board.king(board.turn) if board.is_check() else None
    return {"moves": moves, "check": chess.square_name(king) if king is not None else None}


@app.get("/api/board/move")
def board_move(
    fen: str = Query(..., min_length=10),
    move: str = Query(..., min_length=4, max_length=5, description="UCI, e.g. e2e4"),
    depth: Optional[int] = Query(None, ge=8, le=20),
):
    """Play a move on the sandbox board: apply it server-side (so castling,
    en passant and promotion stay correct) and have Stockfish grade it."""
    try:
        board = chess.Board(fen)
    except Exception:
        raise HTTPException(status_code=422, detail="Could not read that position.")
    reason = _fen_error(board)
    if reason:
        raise HTTPException(status_code=422, detail=reason)
    if board.is_game_over():
        raise HTTPException(status_code=409, detail="The game is already over.")

    try:
        mv = chess.Move.from_uci(move)
    except Exception:
        raise HTTPException(status_code=422, detail="Could not read that move.")
    # Auto-promote to a queen if the player didn't specify a promotion piece.
    if mv and mv.drop is None and mv not in board.legal_moves and len(move) == 4:
        promo = chess.Move.from_uci(move + "q")
        if promo in board.legal_moves:
            mv = promo
    if mv not in board.legal_moves:
        raise HTTPException(status_code=422, detail="That isn't a legal move here.")

    san = board.san(mv)
    after = board.copy()
    after.push(mv)
    out = {
        "san": san, "uci": mv.uci(), "new_fen": after.fen(),
        "turn": "white" if after.turn == chess.WHITE else "black",
        "check": after.is_check(),
        "game_over": _game_over_info(after),
        "graded": False,
    }

    # Grade with the engine unless it's unavailable or the move ended the game
    # (a game-ending move needs no grade, and engines can't search a finished game).
    analyzer = EngineAnalyzer.create()
    if analyzer is not None and out["game_over"] is None:
        # The board answers every move, so it searches no deeper than a review.
        depth = _search_depth(depth, min(12, REVIEW_DEPTH))
        result = analyzer.grade_move(fen, mv.uci(), depth=depth)
        if result.get("timed_out"):
            raise HTTPException(status_code=503, detail=TIMEOUT_MESSAGE)
        if not result.get("error"):
            out.update(result, depth=depth)
            out["graded"] = True
    return out


def _extract_ratings(stats: dict) -> Dict[str, dict]:
    out = {}
    for key in ("chess_blitz", "chess_rapid", "chess_bullet", "chess_daily"):
        block = stats.get(key) or {}
        last = block.get("last") or {}
        best = block.get("best") or {}
        rec = block.get("record") or {}
        if last or best:
            out[key.replace("chess_", "")] = {
                "rating": last.get("rating"),
                "best": best.get("rating"),
                "record": {"w": rec.get("win"), "l": rec.get("loss"),
                           "d": rec.get("draw")},
            }
    return out


# Serve the static assets (css/js). Mounted last so /api and / take precedence.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn

    # Bind to all interfaces inside a container; hosts inject the port via $PORT.
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app:app", host=host, port=port, reload=False)
