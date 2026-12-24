# Plan: keep player progress in the visitor's browser

Base: `origin/main` at 898d571. Status: approved by the user, after a revision that
followed Gemini Hydrogen's critique.

## Goal

On the public site, a player's progress (game history, focus habit, mistake cards)
survives server restarts, and nobody else can read or change it. Moving to a hosted
database (Neon) later must stay possible without redoing the page or losing progress.

Not in scope: accounts, syncing devices, Neon itself, changes to how habits or card
schedules work.

## How it works today

- `chessstats/profile.py` mixes the rules (which habit, when a card returns) with SQLite.
- A Deep report writes progress as a side effect in `_build_report` -> `_update_profile`,
  keyed only by username. The finished report, including `focus_habit`, is cached and
  shared by everyone who asks for that username.
- `/api/trainer/due` and `/api/trainer/answer` trust any username.
- Render's free plan loses the SQLite file on every restart.

## Design

**One setting, `PROGRESS_STORE`**, read when needed rather than at import:
- `server` (default): exactly as now. For local use, where the SQLite file lasts.
- `browser`: the server stores nothing about players, whatever `PROFILE_DB` says.
  `render.yaml` uses this.

`index()` stamps the mode into the page as `<meta name="progress-store">`, so the Practice tab knows it before any report
has run.

**The server keeps the rules but is stateless in `browser` mode.**

| Step | What happens |
|---|---|
| Deep report finishes | The report has `focus_habit: null` and `progress_facts`: per game `{uuid, end_time, causes}`; per mistake the lasting fields of today's `cards` table (including `what` and `ask`) plus the display fields from `card_view`. The schedule (`level`, `due_at`, `last_result`, `created_at`) is the visitor's, so the page adds it. These are facts about public games, the same for every visitor, so the shared cache stays safe. About 40 KB per report on Render. |
| Page receives it | Saves the games, replacing earlier copies as SQLite does, and new cards, due now. Existing cards keep their schedule. |
| Focus habit | `POST /api/progress/focus` with the newest 1,000 games and the saved habits. The server sorts the games by `(end_time, uuid)` as SQLite does, and returns the habit to show plus only the habits that changed. |
| Cards due | Chosen in the page, with no request: due now, focus habit first, then oldest. |
| Answering a card | `POST /api/progress/answer` with that one card and the move. Returns the grade, the new level and the **delay in seconds** until the card is due. |

As now, the focus habit only appears on Deep reports.

**In the page, all of this goes through one `Progress` object** with async methods:
`applyReport`, `due`, `answer`, `exportBackup`, `importBackup`, `clear`. One version calls
today's `/api/trainer/*` routes, the other uses the browser. The rest of `app.js` doesn't
know which is in use.

**Storage is IndexedDB, not localStorage.** One real profile is 161 KB after 41 games
(329 cards), so a few hundred games would approach localStorage's 5 MB. Three stores
match today's tables, with lower-cased usernames:

| Store | Key |
|---|---|
| games | username, uuid |
| cards | username, card_id |
| habits | username, habit_key, started_at (SQLite's row number isn't unique across browsers) |

All times are Unix **seconds**. Cards and habits also have `updated_at`.

**Coming back without running a report:** the page remembers the last username, so
Practice opens that player's due cards straight away. When more than one player has saved
progress, Practice shows a small picker, so looking up someone else never hides your deck.

## Rules that prevent lost or mixed-up progress

1. The page never replaces a whole profile. It adds games and cards by id and changes one
   card or habit in a transaction.
2. A focus reply is saved only if the stored habits are still the ones that were sent.
   If another tab changed them, the page asks once more with the current ones.
3. An answer updates only the card it was for, and only if that card still exists.
4. Replies for an earlier report, player or deck still save to the right player, but don't
   change what is on screen. `runReport` already works this way with `REPORT_RUN`; the
   deck gets the same kind of counter.
5. A failed or timed-out answer changes nothing.
6. The page works out due times from its own clock plus the returned delay, so a wrong
   computer clock doesn't shift the schedule.
7. If the browser blocks storage or is full, the report still works and the Practice tab
   says progress can't be saved.

## Keeping progress safe

- **Download backup / Restore** on the Practice tab. The file is JSON with a format
  version. Restoring merges: for the same card or habit, the later `updated_at` wins. If
  that leaves two active habits, the one started first stays and the other is dropped.
  The file is untrusted: checked for size and shape, and escaped on display.
- **Clear my progress** for the player shown, with an in-page confirmation.
- One note for every browser: "Progress is saved in this browser only. Download a backup
  to keep it safe. Some browsers, such as Safari, may delete it after 7 days without a
  visit."

## Server limits

- `/api/progress/*` refuses bodies over 512 KB, counted as they are read, not from the
  `Content-Length` header.
- `focus`: at most 1,000 games, known causes only, counts of zero or more.
- With the full 1,000 games, older ones may be missing, so `focus` leaves out the "you
  graduated" line for a habit that started before the oldest game sent. Otherwise it
  would claim a rate it can't know.
- Refusals are one short message. The framework's usual reply repeats the bad input for
  every error, which can be much bigger than the request.
- `answer`: valid id and UCI patterns, `positions.position_error` and game-over checks
  before Stockfish sees the position, level within range. It joins `ENGINE_PATHS`.
- Grading, including auto-queening and not counting a timeout as a miss, moves into one
  helper used by both the old and new answer routes.
- In `browser` mode the old `/api/trainer/*` routes report that they are off. In `server`
  mode the new routes do.

## Keeping Neon possible

- The rules move to `progress.py` and work on plain data. `profile.py` stays as a small
  storage layer (SQLite now). Neon would be a second storage layer with the same methods.
- Browser records and backups hold every field of today's tables, with keys that are
  unique across devices, so they can be imported.
- The page already goes through `Progress`. With Neon it could go back to server-style
  calls, plus a private key per visitor and a one-time upload of what the browser holds.
- The storage decides which habit is newest: SQLite by its row number, as before, and the
  browser by `started_at`.
- Nothing for Neon is built now: no keys, no unused settings.

## Delivery: two PRs

**PR 1, server (nothing visible changes).** Split `profile.py`; add the setting, the page
stamp, the two routes, `progress_facts` and the README entries. The default stays
`server`. Existing profile and trainer tests pass unchanged. New tests:
- both modes give the same habit, wins and schedule for the same games, in any order
- promotion, good grades, timeouts and no Stockfish on the new answer route
- oversized bodies, bad positions, finished games and bad fields are refused
- `browser` mode writes no file, and a cached report holds nothing about a visitor

**PR 2, page and switch-over.** `Progress`, IndexedDB, backup, clear, the note, and
`PROGRESS_STORE=browser` in `render.yaml`. Browser tests:
- progress survives a reload and a server restart
- Practice works before any report has run, and the picker switches between players
- a second Deep report doesn't reset or duplicate cards; two tabs at once
- switching player while a request is under way; the game review uses the right habit
- a failed answer; storage blocked; more than 1,000 games
- backup and restore: newer and older copies, two active habits, a broken file
- `server` mode still works

**Undo:** set `PROGRESS_STORE` back to `server`. Browser data stays where it is.

## Critique: what changed

- **Accepted:** mode known before a report; stable habit keys; saving only changed habits
  after a check; full card fields; no failure past the game limit; sorting on the server;
  seconds everywhere and delays instead of due times; on-screen guards; lower-case names;
  one grading helper; body limit; a player
  picker; extra tests.
- **Cut, as suggested:** detecting Safari, and `navigator.storage.persist()`.
- **Done differently:** the critique offered a 2,000-game limit or sending only the games
  a habit needs. Sending the newest 1,000 is simpler (about 170 KB) and covers far more
  than the 20 games used to choose a habit.

## Changed while building PR 1

`README.md` ("Progress kept in the browser") has the exact shapes PR 2 needs. The text
above is up to date; these points differ from the version the user approved:

- `progress_facts` leaves out the schedule fields, so nothing that looks like a visitor's
  progress is in the shared cache. The page sets them when it saves a new card.
- Games are replaced by `uuid`, not only added, to match SQLite.
- `focus` leaves out a claim it can't support when it was sent only the newest 1,000 games.
- The new routes are off in `server` mode.
- The page sets `updated_at` on cards and habits. The server ignores it.
- An answer such as `a1a1` crashed the old route with a 500. Both routes now return 422.

## Changed while building PR 2

- **A backup holds every player saved in the browser**, because the note promises it
  keeps "progress" safe. Clear is for the player shown.
- **An answer counts only if the card is still as the deck loaded it** (rule 3 asked
  only that it still exists). Otherwise the same card answered in two tabs would be
  scheduled twice. The page shows the grade and says the schedule wasn't changed.
- **A focus reply isn't saved if the player has no games left.** Rule 2 alone would let
  a first reply, sent with no habits, bring one back after Clear.
- **The picker also shows** when the player just looked up has nothing saved but
  someone else does. Only a player with saved progress is remembered.
- **Restore**: games already here are kept, since they have no `updated_at`. Dates in
  the future are refused for games and habits, where they would stop a habit moving on.
  For cards and `updated_at` they are brought back to a sensible limit, because this
  page's own clock set them and may have been wrong.
- **A card can be skipped after a failed answer**, so a restored card that the server
  refuses doesn't block the deck.
- **A game review waits for the focus reply**, so it is given the right habit.
- If saving or the focus request fails, the Analysis tab says why in the habit's place.
- A Deep report that finishes after the page is closed isn't saved, unlike in `server`
  mode. Running it again saves it, and is quick while the server has it cached.
