# Security: what matters here, and what doesn't

For anyone changing or reviewing Chess Stats, people and coding agents alike. Use it
to decide how careful a change needs to be. It describes the public site; a copy
run on your own computer has only you to protect against.

## What we're protecting

The app has no accounts, passwords, payments or API keys, and it only reads public
chess.com data. That leaves three things worth protecting, in this order:

1. **The visitor's browser.** Text from elsewhere must never run as code in the page.
2. **The site staying up.** It runs on a free server with 0.1 CPU and 512 MB, so one
   visitor can overload it by accident.
3. **Players' progress.** On the public site it stays in the visitor's own browser. The
   server must not store it, or show it to anyone else.

## What we don't trust

- Everything in a request: usernames, positions (FEN), moves, `depth`, JSON bodies and
  headers. `X-Forwarded-For` counts only as far as `RATE_LIMIT_TRUSTED_PROXIES` says.
- **Everything chess.com returns.** Players choose their names, and game text (PGN) can
  hold anything.
- **Backup files, and what's already in the browser's storage.** Someone can be sent a
  hostile backup to restore.

## Rules, and where they're kept

| Rule | Where |
|---|---|
| Escape outside text before it goes into `innerHTML` | `esc()` in `static/app.js`, `tests/test_frontend_escape.py` |
| Check a backup fully before saving any of it | `static/app.js`, `tests/browser/test_progress.py` |
| Check a position before Stockfish sees it; an impossible one can crash it | `position_error` in `chessstats/positions.py` |
| Give every API route a rate limit, and list new Stockfish routes as `engine` | `chessstats/ratelimit.py` |
| Run bulk Stockfish work only through the shared queue | `chessstats/bulk.py` |
| Cap the depth and time of every search | `MAX_DEPTH`, `ENGINE_SEARCH_TIMEOUT` |
| Cap what one report downloads and the size of each chess.com reply | `chessstats/chesscom.py`, `tests/test_download_limits.py` |
| Cap every cache and queue | `app.py`; remembered reviews in `chessstats/engine.py` |
| Read a request body only through `_read_body`, which caps its size, and never repeat it in an error | `app.py`, `tests/test_trainer.py`, `tests/test_progress.py` |
| With `PROGRESS_STORE=browser`, never store or log what `/api/progress/*` receives | `app.py`; `tests/test_progress.py` covers storing, but nothing tests logging |
| Never commit secrets, real progress data or `.cache/` | `.gitignore`, `AGENTS.md` |

Changing one of these needs a test, and a mention in the PR description.

## What we accept

Don't add code for these without asking first:

- **Anyone can look up any username.** The data is already public on chess.com.
- **Usernames can appear in server logs,** because they are part of the report's address.
- **Someone using many addresses can still slow the site down.** The limits stop
  accidents and single visitors, not a determined attack. The fix is to wait, or to
  pause the service.
- **Players can edit their own progress.** It's in their browser and affects only them.
- **No login, CSRF tokens or encryption of saved progress.** There is no account to take
  over and nothing secret in it.
- **The site sleeps and restarts.** Anything the server must remember needs another plan.

## Known gaps

Worth closing, but not urgent:

- Chart.js loads from a CDN by exact version, without an integrity hash. The fonts'
  stylesheet comes from Google, which can't be pinned that way.
- The server sends no Content-Security-Policy, so escaping is the only defence against
  injected text.
- The Docker container runs as root.

## Reporting a problem

Open a GitHub issue. If strangers could use it against visitors, leave out the details
and ask for a private way to send them.
