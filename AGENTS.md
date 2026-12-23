# Chess Stats: instructions for coding agents

A FastAPI dashboard that analyses a player's chess.com games, with optional
Stockfish analysis. The frontend is plain HTML/CSS/JS with no build step.
See `README.md` for features, the API and the full project layout.

This file is shared by every coding agent. `CLAUDE.md` only imports it, so
make changes here.

## Commands

Setup: follow "Setup & run" in `README.md`. Then:

- Run the app: `.venv/bin/python app.py`, then open http://127.0.0.1:8000
- Run all tests, with no setup needed beyond `uv`:
  `uv run --no-project --python 3.11 --with-requirements requirements-dev.txt pytest -q`
- Run one test file: add its path, e.g. `tests/test_pgn.py`
- Browser tests (`tests/browser/`) skip locally unless Chromium is installed
  (`uv run --no-project --python 3.11 --with-requirements requirements-dev.txt playwright install chromium`),
  and fail in CI if the browser is missing.
- Check the frontend's syntax: `node --check static/app.js`

Python 3.11 is the version used by CI and the Docker image.

## Where things are

- `app.py`: API routes, in-memory caches and background jobs
- `chessstats/`: analysis code. `analysis.py` scores the six skills,
  `engine.py` runs Stockfish, `profile.py` stores habits and trainer cards
- `static/`: the frontend, mostly `app.js`
- `tests/`: pytest suite; shared fixtures are in `conftest.py`

## Conventions

- Add or update tests with every behaviour change. For a bug, write a test
  that fails first.
- Tests must never call chess.com or need Stockfish. `conftest.py` turns the
  engine off and gives each test its own profile database.
- The app must keep working without Stockfish. Engine features are optional.
- Label estimated scores as estimates; don't present a proxy as a measurement.
- If you change the fields of `GameEval`, bump the version tag in
  `EngineAnalyzer._cache_key`, or old cached results will be loaded.
- Escape text from chess.com or the user before putting it in `innerHTML`.
- Don't edit the `?v=` numbers in `static/index.html`; the server replaces them
  with a content hash.
- Update `README.md` when an API route, setting or feature changes.

## Git and safety

- Work on a branch and open a PR. Don't commit directly to `main`: every push
  to `main` redeploys the live site on Render.
- This repo is public. Never commit secrets, `.cache/`, or local agent settings
  such as `.claude/settings.json`.
- Keep a PR to one topic, and run the tests before opening it.
- When another agent may be working at the same time, use a separate worktree
  and stay within the files your task names.
