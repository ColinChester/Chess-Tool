# Chess Stats ♟

A local web dashboard that pulls your **chess.com** game history, analyzes it, and
gives skill scores, an opening breakdown, time-management insights, and
personalized tips — inspired by [Aimchess](https://aimchess.com).

No account, API key, or login required: it uses the free, read-only
[chess.com public data API](https://www.chess.com/news/view/published-data-api).

## Try it live

The app is hosted at **<https://chess-stats-3uxs.onrender.com>**. Enter any
chess.com username and click **Analyze**.

It runs on Render's free tier, so the first visit after a quiet spell can take
about a minute while the server wakes up, and engine analysis uses lighter
settings than a local run (see [Free hosting on Render](#free-hosting-on-render)).

## Skills measured

Like Aimchess, it scores six areas (0–100):

| Skill | How it's measured | Confidence |
|-------|-------------------|------------|
| **Time Management** | Per-move clock data (`%clk`): flagging, time scrambles, moves under 5s. Live games only; daily games are left out | High |
| **Openings** | With Stockfish: your evaluation after move 15 (games that ended sooner are left out). Without: your overall score rate | High with Stockfish, otherwise Estimate |
| **Endgames** | Outcome in games that reached an endgame | Medium |
| **Advantage Capitalization** | Do you win when you out-accuracy your opponent? | Estimate |
| **Resourcefulness** | Do you save points when out-played? | Estimate |
| **Tactics** | Accuracy + quick wins/losses as a proxy | Estimate |

### Personalized tips — click for the full coaching detail

The **Personalized tips** card lists your highest-priority focus areas. Click any
tip to open a detailed coaching view with two parts:

- **Why this is worth your attention** — a rationale grounded in *your* numbers
  (e.g. "Tactics is your lowest skill at 2.9/100… 4.1 blunders/game… you reached a
  winning position in 32 games but converted only 50%").
- **Concrete steps to improve** — specific, actionable advice with drills, habits,
  and a trackable target (e.g. "cut blunders/game from 4.1 to ~2.0").

### This week's focus — one habit at a time

With **Deep** analysis on, every report records which named mistakes (hung a
piece, ignored a threat, allowed a fork, ...) happened in each of your games,
in a small per-player profile. From that history the tips card leads with
**This week's focus**: a single habit to build, chosen from a ladder that puts
beginner basics first (don't hang pieces, see the opponent's threats) — the
first cause you make at least once every four games over your last 20, or
your most common one. You get an if-then plan to practise ("When I'm about to
move, I'll ask: can this piece be taken, and is it defended?"), the rate you
started at, the rate since, and a status (*new*, *improving*, *steady*,
*worse*). After 10+ games at 40% or less of your starting rate the habit
**graduates** and the next one takes over. Progress notes only ever compare
you with your own past, never with other players. See
[`chessstats/profile.py`](chessstats/profile.py). A server can also leave this
profile to each visitor's browser, as the public site does: see
[Where progress is saved](#where-progress-is-saved).

### Drill-down detail panels

Click any skill card (or the Record card) to open an in-depth breakdown — modeled
on the Aimchess report sections — with a chart, an **Interpretation** (✅/🔥/⚠️
callouts), and **How to improve** steps. A panel with nothing to chart leaves the
chart out, and if Chart.js can't be loaded the whole report still works, with a
short note where each chart would be:

- **Win Rate** — win/draw/loss split for White, Black, and overall.
- **Openings** — average engine score after move 15 (overall + per colour,
  leaving out games that ended sooner),
  your openings grouped **by name** and split into **White / Black** lists with
  win/draw/loss bars, plus **gameplay-specific, colour-aware tips** for your
  single most-played White and Black opening (drawn from a built-in plan
  knowledge base combined with where your errors actually cluster).
- **Tactics** — blunders / mistakes / inaccuracies per game vs. your opponents,
  plus where your errors happen (opening / middlegame / endgame) and avg centipawn loss.
- **Advantage Capitalization** — % of games converted when you reached +1.5 / +2 / +3 / +4.
- **Resourcefulness** — % of games saved when you fell to −1.5 / −2 / −3 / −4.
- **Time Management** — time spent per phase and flagging (live games only).
- **Endgames** — a dedicated breakdown of how you convert winning, hold equal,
  and save losing endgames, with the specific games where you threw a win or
  pulled off a save (linked to chess.com).

### Move-by-move game review (chess.com-style)

Every game in the **Recent games** list has a **Review** button that opens a
full move-by-move breakdown powered by Stockfish (depth 14):

- a board you can step through (← / → keys or the nav buttons) with the last
  move highlighted and a live **evaluation bar**;
- each move **classified** — Brilliant / Best / Excellent / Good / Book /
  Inaccuracy / Mistake / Blunder — with a colour-coded summary (Brilliant is a
  sacrifice that the engine agrees with);
- for every move: the **engine's recommended move** and principal line;
- **plain-language explanations** for every move, good or bad:
  - a good move says *why it works*: the tactic it plays (fork, pin, skewer,
    discovered attack, sacrifice, mate threat), the threat it stops or the
    piece it saves, or the quieter idea behind it (developing, castling,
    pushing a passed pawn), plus where the engine's line goes and what it wins;
  - a mistake says what went wrong, then *why the opponent's reply hurts*
    (the same analysis applied to their best answer, with its line) and *why
    the better move works*.
  Every piece and square named is checked on the board, and material claims
  about a line are only made when the evaluation backs them up.

Stockfish's results for the last 100 reviews are kept in memory for 30 minutes from
when each one started. Until then, opening the game again, from either player's side,
needs no new searches. A second request for a review that is still running shares its work.

### Practice — early/mid-game drills

A standalone **Practice** tab teaches opening/middlegame fundamentals (center,
development, king safety, common plans) as a curated guide, then drills them:
you're shown a position and asked to find the right idea, your move is graded
by Stockfish, and you get a hint / retry / next-position flow with a running
score. No chess.com account needed — drill FENs are generated from short,
known-legal move sequences. See [`chessstats/practice.py`](chessstats/practice.py).

### Your mistakes — a spaced-repetition trainer

Above the curated drills, the Practice tab has a deck built from **your own
games**: every mistake a Deep report finds (with the engine's better move)
becomes a card showing the position before you went wrong. Find a better move
than the one you played; hints come one at a time (which piece, the idea to
look for, then the move). With Stockfish the move counts if it grades Good or
better, otherwise it must be the engine's move. Solved cards come back after
1, 3, 7, 14, 30 and 90 days and then retire; a miss resets the card and shows
it again in ten minutes. Cards for your current focus habit come up first.

### Where progress is saved

Your progress is your analysed games, focus habits and mistake cards.

- **Run locally** (`PROGRESS_STORE=server`, the default), it is in a SQLite file on
  your computer.
- **On the public site** (`PROGRESS_STORE=browser`), it is in your own browser, in
  IndexedDB. The page sends the server your games' mistake counts and habits, or
  the card you answer, to be worked out, but the server stores none of it. So a
  restart loses nothing, and other visitors can't see or change it (anyone who uses
  the same browser profile can). It doesn't follow you to another browser or device.

In the second case the Practice tab opens your due cards without a new report, and
has a few more controls:

- a **Player** picker, when there is more than one player to choose from;
- **Download backup** and **Restore**. The file (JSON) holds every player saved in
  the browser. Restoring adds to what is there: for the same card or habit the later
  copy wins, and if a player ends up with two active habits, the one started first
  stays. A file that isn't a sound backup changes nothing;
- **Clear my progress**, for the player shown, after a confirmation.

Some browsers, such as Safari, may delete saved data after 7 days without a visit,
so download a backup now and then. If the browser blocks storage or is full, reports
and drills still work and the Practice tab says that progress can't be saved. A Deep
report is saved when the page receives it; if you leave before then, run it again.

### Board — analysis sandbox

A **Board** tab is a free-form analysis board: set up any position with
drag-and-drop pieces (or paste a FEN), pick the side to move, then play it out
with full legal-move validation and game-over detection (checkmate, stalemate,
insufficient material, etc.). Click any move in the list to see the position after
it, with an arrow for the move; **Back to current position** returns you to the end
of the line. Playing a move from an earlier position replaces the moves after it,
and a note under the board says so while you look back. **Undo** also cancels a
move that is still being graded.

### Background pre-warming

When you load a report, the app immediately starts analyzing your most recent
games with Stockfish **in the background** (up to `WARM_THRESHOLD`, default 40) —
even if “Deep” is unchecked. A status badge shows progress
(`⚙ Analyzing… 12/40 ready` → `✅ ready`). By the time you tick **Deep**, the work
is usually already cached, so it returns instantly. The warmer is a daemon thread,
de-duplicated per user, and writes to the same per-game cache as the deep pass. It
shares one limit with Deep reports (`DEEP_JOB_WORKERS`) and makes way for them: a run
stops after its current game when a Deep report is waiting, and is skipped if too many
runs are queued. It also stops when someone opens a game review, so that the review
gets the CPU, and no run starts during one; ticking **Deep** analyses the games it
didn't reach. The badge is hidden when nothing is being analysed.

### Hybrid design — statistical now, engine optional

The base analysis needs **no chess engine**. The skills marked *Estimate* are
proxies derived from game results and chess.com's own post-game accuracy data. For true move-quality
scoring you can plug in **Stockfish** (the "hybrid" deep pass):

```bash
brew install stockfish        # or set STOCKFISH_PATH
```

Then tick **“Deep (Stockfish)”** in the UI (or pass `engine=true` to the API).
If some games still need the engine, the deep pass runs **in the background**:
the quick statistical report appears right away with a progress badge, and the
page polls `/api/deep-job?job=…` and swaps in the deep report when it's done.
The engine evaluates every position to compute real centipawn loss, move-15
scores, advantage/disadvantage buckets, and endgame evals — powering the
tactics / advantage / resourcefulness / endgame panels and scores. The first
deep run takes ~1–2 minutes (depth 12); **results are cached per game** in
`.cache/engine/`, so re-runs only analyze new games and return instantly. See
[`chessstats/engine.py`](chessstats/engine.py) and
[`chessstats/details.py`](chessstats/details.py).

## Setup & run

Needs Python 3.11 or newer.

```bash
git clone https://github.com/ColinChester/Chess-Tool.git && cd Chess-Tool
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py            # or: uvicorn app:app --reload
```

Open <http://127.0.0.1:8000>, enter a username, click **Analyze**.
Deep-link: `http://127.0.0.1:8000/?u=YOUR_USERNAME`.

## Tests

```bash
pip install -r requirements-dev.txt
playwright install chromium   # optional locally; needed to run tests/browser/
pytest
```

The suite covers PGN/move parsing, the six skill scores, the Board and
practice endpoints, the engine cache, and Playwright browser checks in
`tests/browser/`. It never calls chess.com and forces Stockfish off, so it runs
the same everywhere; the one deep-job test that needs a real Stockfish binary
skips without it, and `tests/browser/` skips locally if Chromium is not
installed. GitHub Actions installs Chromium and runs the full suite on every
push to `main` and every PR (`.github/workflows/tests.yml`).

The suite keeps Stockfish off. To check the real app with Stockfish and a browser,
on made-up games, run `tools/verify_app.py` the same way (about 25 seconds):

```bash
uv run --no-project --python 3.11 --with-requirements requirements-dev.txt python tools/verify_app.py
```

## Deploy (Docker)

The included `Dockerfile` bundles **Stockfish**, so the engine features work out
of the box. The server binds `0.0.0.0` and reads the listen port from `$PORT`,
which is what most hosts inject.

```bash
docker build -t chess-stats .
docker run -p 8000:8000 chess-stats     # then open http://127.0.0.1:8000
```

This image runs on any host that builds from a Dockerfile (e.g. Render,
Fly.io, or a small VPS). The on-disk engine cache (`.cache/`) is ephemeral on
such hosts and is simply recomputed after a restart. If Stockfish ever isn't
present, the app still runs and disables the deep-analysis endpoints.

With the default `PROGRESS_STORE=server`, the player profiles (focus habit
history and the mistake deck) live in `.cache/profiles.sqlite3` too, and those
can't be recomputed, so mount a volume over `.cache` to keep them across restarts
and rebuilds:

```bash
docker run -p 8000:8000 -v chess-stats-cache:/app/.cache chess-stats
```

### Free hosting on Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/ColinChester/Chess-Tool)

`render.yaml` is a Render Blueprint for its free web service: in the Render
dashboard choose **New > Blueprint** and pick this repository (or use the
button above). Render asks for `CHESSCOM_CONTACT` once, builds the Docker
image, and redeploys each push to `main` once its GitHub checks pass.

The free instance is small, so the Blueprint lowers the engine settings below
(one Stockfish thread, small hash tables, depth 8 for reports and at most 10
for reviews and grading, 10 games pre-warmed, one bulk engine job at a time).
It also sleeps after 15 minutes without
visitors, so the first visit after a quiet spell waits about a minute, and it
has no lasting disk: the engine cache starts fresh after every restart. Players'
progress is safe from that, because the Blueprint sets `PROGRESS_STORE=browser` and
each visitor's browser keeps its own (see
[Where progress is saved](#where-progress-is-saved)). To go back to profiles on the
server, set it to `server`; what browsers have saved stays there.

### Configuration for public hosting

| Variable | Default | What it does |
|---|---|---|
| `CHESSCOM_CONTACT` | *(unset)* | Email or URL put in the User-Agent sent to chess.com, which asks API users to identify themselves. **Set this before hosting publicly.** |
| `REPORT_CACHE_MAX` | `100` | Most finished reports kept in memory (least recently used dropped first; 10 min TTL), and most finished Deep jobs (30 min TTL). A Deep one takes up to about 0.7 MB. |
| `GAMES_CACHE_MAX` | `50` | Most users whose raw games are kept in memory for reviews (30 min TTL). |
| `GAMES_CACHE_GAMES` | `3000` | Most games kept that way for all users together, at about 6 KB each. |
| `DEEP_JOB_WORKERS` | `1` | Bulk Stockfish jobs that may run at once, counting Deep reports and background pre-warming together. Extra Deep jobs queue, ahead of any pre-warming. |
| `DEEP_QUEUE_MAX` | `8` | Deep reports that may wait for a free slot (at least 1). When that many are waiting, a new request still gets the statistical report, with a message to try Deep again shortly. |
| `DEEP_QUEUE_PER_VISITOR` | `4` | How many of those may be waiting for the same visitor (at least 1). Visitors are told apart as for the rate limits, so set `RATE_LIMIT_TRUSTED_PROXIES` correctly. |
| `WARM_QUEUE_MAX` | `4` | Pre-warming runs that may wait for a free slot; more are skipped. `0` pre-warms only when a slot is free. |
| `PROFILE_DB` | `.cache/profiles.sqlite3` | SQLite file for player profiles (focus habit history, mistake deck). `off` disables profiles: nothing is stored. |
| `PROGRESS_STORE` | `server` | Who keeps players' progress. `server` uses the `PROFILE_DB` file. `browser` is for public hosting: the server stores nothing about players, whatever `PROFILE_DB` says, the `/api/trainer/*` routes are off and the `/api/progress/*` routes are on. See [Where progress is saved](#where-progress-is-saved). |
| `ENGINE_THREADS` | number of CPUs | Threads for the review/grading engine; bulk analysis runs one fewer single-threaded process. Lower it on a small host. |
| `ENGINE_HASH_MB` / `ENGINE_BULK_HASH_MB` | `256` / `64` | Stockfish hash table size (MB) for the review/grading engine and for each bulk process. |
| `ENGINE_IDLE_CLOSE` | `0` | Close the review/grading engine when a background or Deep run is about to start its own, if it has been idle for this many seconds. Saves memory on a small host, but the next review or graded move waits for Stockfish to start again. `0` keeps it open. |
| `ENGINE_DEPTH` / `REVIEW_DEPTH` | `12` / `14` | Search depth for report analysis and for move-by-move reviews and grading. |
| `MAX_DEPTH` | `20` | Deepest search a request may ask for with `depth=` (8 to 20); higher values are lowered to it, and it also caps `REVIEW_DEPTH`. Lower it on a public host. |
| `ENGINE_SEARCH_TIMEOUT` | `120` | Seconds Stockfish may spend on one position before it is treated as hung and killed. The result is an error, never a shallower search. Keep it far above your slowest normal search: raise it for deep searches on a slow machine. |
| `WARM_THRESHOLD` | `40` | Recent games analysed in the background (and in a Deep report). |
| `RATE_LIMIT_REPORT` | `10` | Reports (`/api/report`) each visitor may request per minute. Reports call chess.com and start background engine work. |
| `RATE_LIMIT_ENGINE` | `30` | Stockfish calls (review, drill grading, Board moves, mistake-card answers) per visitor per minute. |
| `RATE_LIMIT_API` | `240` | Other API calls per visitor per minute, including the page's progress polling. |
| `RATE_LIMIT_TRUSTED_PROXIES` | `0` | How many proxies sit in front of the app and append to `X-Forwarded-For`. Leave at `0` when visitors connect directly; set it (usually `1`) behind a hosting platform's proxy or a tunnel so each visitor is counted separately. |

```bash
docker run -p 8000:8000 -e CHESSCOM_CONTACT=you@example.org chess-stats
```

Rate limits are per visitor over a rolling minute; a request over the limit
gets HTTP 429 with a `Retry-After` header, and the page shows the wait. Set any
`RATE_LIMIT_*` budget to `0` to turn that limit off. Budgets are kept in
memory, so they reset when the app restarts.

## API

Where an endpoint takes `depth` (8 to 20), it is lowered to the server's
`MAX_DEPTH` and the response's `depth` says what was used. Left out, it is
`REVIEW_DEPTH` (for `/api/board/move`, at most 12).

If Stockfish takes longer than `ENGINE_SEARCH_TIMEOUT` on a position, it is
killed and `/api/review`, `/api/practice/grade`, `/api/board/move`,
`/api/trainer/answer` and `/api/progress/answer` return 503 with a `detail` to show; the next request
starts a new engine. A trainer card isn't rescheduled in that case, or if
Stockfish crashes, which is also a 503. (If the answer is the card's stored
engine move, it counts as correct without Stockfish.)

- `GET /api/report?username=NAME&limit=60&time_class=blitz,rapid&engine=false`
  → `overall_skill`, `skills[]`, `overall`, `details`, `games[]`, `tips[]`, `player`,
  and `focus_habit` (`{key, label, kind, if_then, baseline_per_game,
  current_per_game, games_since_start, started_at, status, recent_wins[]}`, or `null`
  without engine data). With `PROGRESS_STORE=browser`, `focus_habit` is always `null`
  and there is also `progress_facts` (see below).
  Also kicks off background engine pre-warming for the user.
  One report reads at most about 50 MB of games from chess.com, roughly the last 12,000
  played, and skips the rest if a single month is over 20 MB (a `502` if that is the
  newest month). If it stops there before
  finding enough games, `meta.searched_back_to` is the oldest month it read (`"2024-03"`)
  and the page says so; otherwise it is `null`.
  With `engine=true` and games still to analyse, this is the statistical report
  plus `meta.deep`: `{job, status, total, cached}`, to follow with
  `/api/deep-job`. If the Deep queue is full, `meta.deep` is instead
  `{job, status: "queued", busy: true, error}`: nothing was queued, `error` says
  so, and polling that `job` returns the same message as an error.
- `GET /api/deep-job?job=JOB`
  → `{job, status, total, cached}` plus `result` (the full report) once `status`
  is `done`, or `error` if it is `error`. `status` starts as `queued`, then
  `running`. A finished job can be collected for 30 minutes. If Stockfish keeps
  hanging, the job stops early: the report covers the games already analysed, or
  the job is an `error` if there are none.
- `GET /api/engine-status?username=NAME`
  → `{available, state, total, cached, warming}` — how many recent games are
  engine-cached. `state` is `running`, `queued`, `ready` (all cached), `idle`
  (no run is coming) or `unavailable` (no Stockfish); `available` is true only
  when there is progress to show (`running` or `ready`).
- `GET /api/review?username=NAME&uuid=GAME_UUID&depth=14`
  → move-by-move review: classified moves, engine best move + line, evals, explanations.
- `GET /api/practice`
  → the curated fundamentals guide + drill positions (no account needed).
- `GET /api/practice/grade?fen=FEN&move=e2e4&depth=14`
  → grades a move (UCI) played from a drill position using Stockfish.
- `GET /api/trainer/due?username=NAME&limit=10`
  → `{cards: [{card_id, fen, side, cause, cause_label, kind, prompt, played_san,
  hints[3], level}], focus, enabled}` — the player's mistake cards due now,
  current focus habit first.
- `POST /api/trainer/answer` with JSON `{username, card_id, uci}`
  → `{correct, played_san, best_san, best_uci, what, graded_by, level, retired,
  next_due_days}` plus `cls`, `comment` and `coach` when Stockfish graded it
  (`graded_by` is `engine`); reschedules the card. The card's own `best_uci` always
  counts as correct. If the deeper grading search disagrees with it, `graded_by` is
  `answer` and those three fields are left out. 404 for an unknown card, 413 for a
  body over 4 KB, 422 for a bad field or an illegal move, 503 if profiles are off.
- `GET /api/board/validate?fen=FEN`
  → legality/game-over check for a sandbox position.
- `GET /api/board/move?fen=FEN&move=e2e4&depth=12`
  → applies a move (UCI) on the analysis board server-side (handles castling,
  en passant, promotion) and returns the new FEN, check/game-over state, and
  an engine grade for the move when Stockfish is available.

### Progress kept in the browser

With `PROGRESS_STORE=browser` the server applies the rules and the page keeps the
records (`BrowserProgress` in [`static/app.js`](static/app.js)). The page can read the mode before any report has run, from
`<meta name="progress-store" content="server">` (or `browser`) in its `<head>`.

All times are Unix seconds. `CAUSE` is a key of `CAUSES` in
[`chessstats/motifs.py`](chessstats/motifs.py), such as `hung_piece`.

**`progress_facts`** is in every report in this mode (and absent in `server`
mode). It is `null` unless the report has engine data, so a quick report shown
while a Deep job runs has `null`, and the job's `result` has the facts:

```
{"games": [{"uuid": "...", "end_time": 1700000000, "causes": {CAUSE: 2}}],
 "cards": [{"card_id", "fen", "best_uci", "best_san", "played_uci", "played_san",
            "cause", "what", "ask",
            "side", "cause_label", "kind", "prompt", "hints"}]}
```

- `games` has every game the engine analysed. `causes` is `{}` for a game with no
  named mistakes; save those too, because rates are per game. Save each game under
  its `uuid`, replacing an earlier copy.
- `card_id` is 40 hex digits and is the same for the same position and wrong move.
  `best_san`, `played_san`, `cause`, `what`, `ask`, `cause_label` and `kind` can be
  `null`. `side` is `white` or `black`, `prompt` is a string and `hints` has up to
  three strings, as in `/api/trainer/due`.
- The facts are the same for every visitor and hold no schedule. For a `card_id`
  that isn't saved yet, the page adds `level: 0`, `last_result: null`, and `due_at`
  and `created_at` set to now. A saved card keeps its schedule.
- To match `server` mode, the cards due are those whose `due_at` is not `null` and
  not later than now, ordered by: `cause` equal to the active habit's `habit_key`
  first, then `due_at`, `created_at` and `card_id`.

**`POST /api/progress/focus`** works out the focus habit. Send it after saving the
facts from a report:

```
{"games": [{"uuid", "end_time", "causes"}],
 "habits": [{"habit_key": CAUSE, "started_at": 1700000000.25, "baseline_per_game": 0.5,
             "status": "active" or "graduated", "graduated_at": null or 1700900000.5}]}
```

- `games`: at most 1,000, in any order. With more saved, send the newest by
  `end_time`, then `uuid`. `end_time` and the counts in `causes` are whole numbers
  of zero or more.
- `habits`: all the player's saved habits, in any order (at most 500; past that,
  send the active one and the newest). It may be left out if there are none.
  `graduated_at` is a time for a `graduated` habit and `null` for an `active` one.
  If two are active, the one with the later `started_at` counts.

→ `{"focus_habit": ..., "changed_habits": [...]}`. `focus_habit` has the same shape
as in `/api/report`, or is `null` if there is nothing to work on. `changed_habits`
holds whole habit records, shaped like those in the request: a habit that just
started or just graduated. It is empty when nothing changed. Save each one under
`habit_key` and `started_at`, which never change once a habit has started. When
`focus_habit.status` is `graduated`, no habit is active until the next request,
which starts one.

With exactly 1,000 games sent, `recent_wins` leaves out a graduated habit that
started before the oldest of them, because its final rate can't be worked out.
`games_since_start` and the current rate also count only the games sent.

**`POST /api/progress/answer`** grades a move for one card:

```
{"card": {"card_id", "fen", "best_uci", "what", "level"}, "uci": "e2e4"}
```

`what` may be `null` or left out. `level` is 0 to 6; a retired card (level 7) is
refused. A pawn move to the last rank without a promotion piece becomes a queen.

→ the same fields as `/api/trainer/answer`, plus `delay_seconds`: how long until the
card is due, or `null` if it is `retired`. Save the new `level`, `due_at` as now plus
`delay_seconds` (or `null`), and `last_result` as `correct` or `wrong`. This is a
Stockfish call for the rate limits.

Both routes ignore fields they don't list, so saved records can be sent as they
are. `detail` is always one string to show, and after any error nothing should be
saved. Errors: 409 if the game is already over at the card's position; 413 for a
body over 512 KB; 422 for a bad field, an unplayable position or an illegal move;
429 over the rate limit; 503 if Stockfish took too long, or if the server is in
`server` mode.

## Project layout

```
app.py                  FastAPI app: report/status/review APIs + serves the dashboard
chessstats/
  chesscom.py           chess.com API client (archives, profile, stats)
  pgn.py                PGN + clock parsing (python-chess)
  analysis.py           the six-skill statistical engine + tips
  details.py            per-skill drill-down panels + endgame analysis
  engine.py             Stockfish: per-game eval, caching, and game review
  motifs.py             names why a costly move went wrong (hung piece, fork allowed, ...)
  ideas.py              names why a move works (tactics, threats, the line that follows)
  bulk.py               one limited queue for Deep reports and background pre-warming
  practice.py           curated fundamentals guide + drill positions
  positions.py          checks a position is playable before it reaches the engine
  ratelimit.py          per-visitor request budgets for public hosting
  progress.py           rules for the weekly focus habit and the own-mistake trainer
                        cards (spaced repetition), on plain data
  profile.py            player profile (SQLite): stores mistake history, habits and cards
tools/verify_app.py     end-to-end check of the real app, on made-up games
static/                 dashboard (HTML/CSS/JS, Chart.js) — Analysis / Practice / Board tabs
.cache/engine/          per-game engine results (auto-created)
.cache/profiles.sqlite3 player profiles (auto-created; PROFILE_DB)
```

## How it was built

Much of this code was written with Claude Code, an AI coding assistant,
working from my direction. Commits it authored are labelled as Claude in the
history.

## Notes & honesty

- Scores are **heuristics**, not true rating-band percentiles (Aimchess compares
  you against peers; that data isn't public). They're calibrated so ~50 ≈ average.
- Accuracy-based skills only use games chess.com has analyzed (most rated live games).
- The tool is read-only and never logs in or modifies your account.
- Board pieces are the "cburnett" set by Colin M.L. Burnett (Wikimedia Commons,
  used under its BSD licence option), inlined as SVG in `static/style.css`.
