# Chess Stats: instructions for coding agents

A FastAPI dashboard that analyses a player's chess.com games, with optional
Stockfish analysis. The frontend is plain HTML/CSS/JS with no build step.
See `README.md` for features, the API and the full project layout.

This file is shared by every coding agent. `CLAUDE.md` only imports it, so
make changes here.

## Commands

Setup: follow "Setup & run" in `README.md`. Then:

- Run the app: `.venv/bin/python app.py`, then open http://127.0.0.1:8000
- Run all tests, with no setup needed beyond `uv`: `python3 tools/run_tests.py`.
  It uses six processes, keeps the Mac awake, stops a test that hangs and says if
  the Mac slept during the run. Don't split the suite by hand. Run one full suite
  at a time, because each peaks at about 3.6 GB of memory.
- If a test fails, run its file again with `-n 0`. If it passes there, report it as
  failing only in parallel; don't dismiss it.
- Run one test file: add its path, e.g. `tests/test_pgn.py`. Any pytest argument
  works; `-n 0` uses one process.
- Browser tests (`tests/browser/`) skip locally unless Chromium is installed
  (`uv run --no-project --python 3.11 --with-requirements requirements-dev.txt playwright install chromium`),
  and fail in CI if the browser is missing. When writing one, call
  `page.set_default_timeout(5000)`, because the default wait is 30 seconds. The
  fake clock keeps running after `page.clock.install()`; add
  `page.clock.pause_at()` when a test counts timer ticks.
- Check the real app end to end, with Stockfish and a browser: follow
  `.claude/skills/verify/SKILL.md`. Every agent can use it, not only Claude. Run it
  before marking a PR ready if the PR touches `app.py`, `chessstats/` or `static/`.
- Keep the Mac awake during any other long command: `caffeinate -ims <command>`.
  `-i` alone doesn't stop it sleeping, and a closed lid on battery still does.
- Check the frontend's syntax: `node --check static/app.js`
- To reuse a long command, wrap it in a function: `t() { uv run ... "$@"; }`.
  The shell is zsh, which runs an unquoted `$CMD` as one word, so a command
  stored in a variable never starts.
- Search with `grep`; some agents' shells don't have `rg`.

Python 3.11 is the version used by CI and the Docker image.

## Where things are

- `app.py`: API routes, in-memory caches and background jobs
- `chessstats/`: analysis code. `analysis.py` scores the six skills,
  `engine.py` runs Stockfish, `progress.py` holds the rules for habits
  and trainer cards, `profile.py` stores them
- `static/`: the frontend, mostly `app.js`
- `docs/SECURITY.md`: what to protect and which risks are accepted. Read it before
  changing input handling, limits, caching, stored progress or hosting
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

- Before starting a fix, run `gh pr list`. If an open PR already makes the
  change, stop and tell the user.
- Work on a branch and open a PR. Don't commit directly to `main`: a push to
  `main` redeploys the live site on Render once its checks pass. That takes a few
  minutes, so wait in the background, not with a `curl` loop in the foreground.
- Open the PR as a draft (`gh pr create --draft`). Mark it ready (`gh pr ready`)
  once the other agent's review is back and every finding is fixed or rejected
  with a reason. Merge, or recommend merging, only PRs that are ready. The user
  can waive the review.
- If you find a bug you aren't going to fix in this PR, file it with `gh issue create`
  and tell the user. Search the open issues first. A bug that is only mentioned in a
  chat gets lost.
- This repo is public. Never commit secrets, `.cache/`, or local agent settings
  such as `.claude/settings.json`.
- Keep a PR to one topic. Run the full test suite on its final commit and report
  the result.
- To check whether a test is flaky, repeat its file, not the whole suite. If it
  failed in the suite, passing alone doesn't clear it: report it. Run the suite
  again only if the commit changed, the run was cut short or skipped the browser
  tests, or the Mac slept during it.
- When another agent may be working at the same time, use a separate worktree
  and stay within the files your task names.

## Briefing another agent

- Confirm on `origin/main` that each feature the brief mentions exists. Old
  branches hold work that was never merged.
- Give a reviewer the original brief, the base and head commits, and the
  `git diff` command to run. Pasting the diff is slow.
- Tell a reviewer which commit the full suite passed on. GitHub runs the suite too, on
  the PR merged into `main`. The reviewer should read GitHub's result for the PR's
  latest commit (`gh pr checks`), then run the tests for the changed code and any
  probes of their own. They should run the full suite only if GitHub has no passing
  result for that commit.
