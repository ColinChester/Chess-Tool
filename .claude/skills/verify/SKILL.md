---
name: verify
description: Check a change to Chess Stats end to end in the real app, with real Stockfish and a real browser. Use before marking a PR ready, and after any change to app.py, chessstats/ or static/.
---

# Verify Chess Stats

The pytest suite runs with Stockfish off and made-up reports, so it can't catch
problems between the engine, the server and the page. This check can. It is an
addition to the suite, not a replacement.

## 1. Run the standard check

From the root of the checkout that has the change:

```bash
v() { uv run --no-project --python 3.11 --with-requirements requirements-dev.txt python tools/verify_app.py "$@"; }
v --shots /tmp/chess-verify
```

It needs Stockfish (`brew install stockfish`) and Playwright's Chromium (see `AGENTS.md`). It tests both
progress modes with the live site's engine settings at once in about 15 seconds, prints PASS or
FAIL for each check, and exits 1 on any failure. `--mode browser` tests only what the
live site uses.

## 2. Look at the screenshots

Open the PNGs in the `--shots` folder. A page can pass every check and still look wrong.
The two charts at the top of the report are always blank here, because Chart.js is
replaced with a stub. If the change touches them, look at them in the running app.

## 3. Check what the change is about

The standard check covers the main path only. Try the change itself in the running app
too, including one case where it should refuse or fail. If later changes could break
the same thing, add a check to `tools/verify_app.py` in the same PR.

## Rules

- **Made-up games only.** This repo is public. Never commit real games, usernames or a
  copy of anyone's progress.
- **Leave `.cache/` alone.** It holds the user's own progress. The script never opens it.
- **Don't contact chess.com** or load-test the live site.
- **Compare with `main` when a check fails.** Run it in a worktree of `origin/main` to see
  whether the change caused the failure. If it didn't, file an issue.

## Report

Say what you ran, each failure with its output, and what you didn't test. Don't
describe something as working if you only read the code.
