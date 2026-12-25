"""End-to-end check of the real app: real server, real Stockfish, real browser.

    uv run --no-project --python 3.11 --with-requirements requirements-dev.txt \\
        python tools/verify_app.py [--mode browser|server|both] [--shots DIR]

The pytest suite runs with Stockfish off and made-up reports. This runs the
whole path instead, with the live site's engine settings (render.yaml): games in,
Deep report, habit and practice cards, an answer, a server restart. Both modes run
at once. It takes under a minute, prints PASS or FAIL per check, and exits 1 on any failure.

The games are generated from a fixed seed. Nothing contacts chess.com, and the
database, engine cache and screenshots go to a temporary folder, so your own
.cache/ is never read or written.
"""
from __future__ import annotations

import argparse
import os
import random
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402
import requests  # noqa: E402

PLAYER, OTHER = "demoplayer", "demovisitor"
GAMES = 12
VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}

BOOT = """
import os, pathlib, sys
sys.path.insert(0, os.getcwd())
import chessstats.chesscom as cc, chessstats.engine as eng
from tools.verify_app import made_up_games
eng.CACHE_DIR = pathlib.Path(os.environ["VERIFY_DIR"]) / "engine"
cc.ChessComClient.recent_games = lambda self, u, limit=60, *a, **k: made_up_games(u)[:limit]
cc.ChessComClient.profile = lambda self, u: {"username": u}
cc.ChessComClient.stats = lambda self, u: {}
def no_network(*a, **k): raise RuntimeError("verify_app must not contact chess.com")
cc.ChessComClient._send = no_network
import uvicorn
uvicorn.run("app:app", host="127.0.0.1", port=int(os.environ["VERIFY_PORT"]), log_level="error")
"""


# -- made-up games -------------------------------------------------------------

def _pick(board: chess.Board, rng: random.Random) -> chess.Move:
    """A weak but plausible move: it likes captures, checks and the centre, and
    often misses what the reply does. That gives the games realistic mistakes."""
    def score(m):
        taken = board.piece_type_at(m.to_square)
        s = VALUE[taken] * 2.0 if taken else 0.0
        if board.is_attacked_by(not board.turn, m.to_square):
            s -= VALUE[board.piece_type_at(m.from_square)] * 1.6
        s += 0.8 * board.gives_check(m) + 2.0 * bool(m.promotion == chess.QUEEN)
        s += 0.15 * (3.5 - abs(chess.square_file(m.to_square) - 3.5))
        s += 0.6 * (board.is_castling(m) or board.piece_type_at(m.from_square) in
                    (chess.KNIGHT, chess.BISHOP) and chess.square_rank(m.from_square) in (0, 7))
        return s + rng.gauss(0, 0.9)
    return max(board.legal_moves, key=score)


def made_up_games(username: str) -> list[dict]:
    """The same games for a username every time, newest first, shaped like the
    chess.com API's."""
    rng = random.Random(f"verify-{username}")
    now, games = int(time.time()) // 86400 * 86400, []
    for i in range(GAMES):
        board, sans, clocks = chess.Board(), [], [300.0, 300.0]
        while not board.is_game_over() and len(sans) < 70:
            side = len(sans) % 2
            clocks[side] = max(5.0, clocks[side] - rng.uniform(1, 8))
            move = _pick(board, rng)
            c = clocks[side]
            number = f"{len(sans) // 2 + 1}{'...' if side else '.'}"
            sans.append(f"{number} {board.san(move)} {{[%clk 0:{int(c // 60):02}:{c % 60:04.1f}]}}")
            board.push(move)
        white_won = {"1-0": True, "0-1": False}.get(board.result(), bool(rng.random() < 0.5))
        mated = board.is_checkmate()
        me_white = i % 2 == 0
        results = ("win", "checkmated" if mated else "resigned")
        names = (username, f"rival{i}") if me_white else (f"rival{i}", username)
        score = "1-0" if white_won else "0-1"
        pgn = (f'[Event "Live Chess"]\n[White "{names[0]}"]\n[Black "{names[1]}"]\n'
               f'[Result "{score}"]\n[ECO "C20"]\n[TimeControl "300"]\n\n{" ".join(sans)} {score}\n')
        games.append({
            "url": f"https://www.chess.com/game/live/{i}", "uuid": f"verify-{username}-{i:02}",
            "pgn": pgn, "end_time": now - i * 7200, "time_class": "blitz", "time_control": "300",
            "rated": True, "rules": "chess",
            "eco": "https://www.chess.com/openings/Kings-Pawn-Opening-1...e5",
            "white": {"username": names[0], "rating": 700, "result": results[not white_won]},
            "black": {"username": names[1], "rating": 700, "result": results[white_won]}})
    return games


# -- the app -------------------------------------------------------------------

class App:
    """The real app in its own process, using only `folder`."""

    def __init__(self, folder: Path, mode: str):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]      # kept when the app restarts
        self.folder = folder
        self.url, self.db = f"http://127.0.0.1:{self.port}", folder / "profiles.sqlite3"
        self.log, self.proc = folder / "server.log", None
        # The live site's engine settings, read from render.yaml.
        live = dict(re.findall(r"- key: (\w+)\s+value: \"?([^\"\n]+)\"?",
                               (ROOT / "render.yaml").read_text()))
        self.env = {**os.environ, **live, "PROGRESS_STORE": mode, "PROFILE_DB": str(self.db),
                    "RATE_LIMIT_REPORT": "0", "RATE_LIMIT_ENGINE": "0", "RATE_LIMIT_API": "0",
                    "RATE_LIMIT_TRUSTED_PROXIES": "0", "CHESSCOM_CONTACT": "verify@example.org",
                    "VERIFY_DIR": str(folder), "VERIFY_PORT": str(self.port)}

    def start(self) -> None:
        with self.log.open("a") as log:
            self.proc = subprocess.Popen([sys.executable, "-c", BOOT], cwd=ROOT, env=self.env,
                                         stdout=log, stderr=log)
        for _ in range(150):
            if self.proc.poll() is not None:
                break
            try:
                if requests.get(self.url, timeout=1).ok:
                    return
            except requests.RequestException:
                time.sleep(0.1)
        self.stop()
        raise SystemExit(f"The server didn't start:\n{self.log.read_text()[-3000:]}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def deep_report(self, user: str) -> dict:
        """A finished Deep report, asked for the way the page does."""
        q = {"username": user, "limit": 60, "engine": "true"}
        end = time.time() + 90
        while time.time() < end:
            report = requests.get(self.url + "/api/report", params=q, timeout=60).json()
            if not report["meta"].get("deep"):
                return report
            time.sleep(0.5)
        raise SystemExit("The Deep report didn't finish in 90 seconds.")


# -- the checks ----------------------------------------------------------------

class Checks:
    def __init__(self, mode: str):
        self.mode, self.failed = mode, 0

    def __call__(self, name: str, passed, detail="") -> None:
        self.failed += not passed
        print(f"{'PASS' if passed else 'FAIL'}  [{self.mode}] {name}"
              + (f"  <- {str(detail)[:400]}" if not passed else ""), flush=True)


def _move(page, uci: str) -> None:
    for square in (uci[:2], uci[2:4]):
        page.locator(f'#dboard .sq[data-sq="{square}"]').click()


def _own_moves(app: App, mode: str, facts: list[dict]) -> list[tuple[str, dict]]:
    """Play each card's own suggested move through the API: [(move, reply)]."""
    out = []
    for c in facts:
        if mode == "browser":
            r = requests.post(app.url + "/api/progress/answer", timeout=60, json={
                "uci": c["best_uci"], "card": {"level": 0, **{
                    k: c[k] for k in ("card_id", "fen", "best_uci", "what")}}})
        else:
            r = requests.post(app.url + "/api/trainer/answer", timeout=60, json={
                "username": PLAYER, "card_id": c["card_id"], "uci": c["best_uci"]})
        out.append((c["best_san"], r.json()))
    return out


def run(browser, mode: str, folder: Path, shots: Path) -> int:
    from playwright.sync_api import expect
    from tests.browser.conftest import site_context

    ok, app = Checks(mode), App(folder, mode)
    try:
        app.start()
        with site_context(browser, app.url) as context:
            page = context.new_page()
            page.set_default_timeout(15000)
            page.goto(app.url)
            page.fill("#username", PLAYER)
            page.check("#engine")
            page.click("#search button[type=submit]")
            expect(page.locator("#pname")).to_contain_text(PLAYER)
            page.wait_for_function("LAST_REPORT && !LAST_REPORT.meta.deep", timeout=90000)
            report = app.deep_report(PLAYER)
            ok("report covers every game and skill",
               report["overall"]["games"] == GAMES and len(report["skills"]) == 6,
               (report["overall"], len(report["skills"])))
            expect(page.locator("#focusHabit")).to_be_visible()     # saved first, then shown
            ok("focus habit is shown", True)
            page.screenshot(path=str(shots / f"{mode}-report.png"), full_page=True)

            if mode == "browser":
                cards = report["progress_facts"]["cards"]
            else:
                with sqlite3.connect(f"file:{app.db}?mode=ro", uri=True) as db:
                    db.row_factory = sqlite3.Row
                    cards = [dict(r) for r in db.execute("SELECT * FROM cards")]
            best = {c["card_id"]: c["best_uci"] for c in cards}
            ok("the Deep report made practice cards", len(cards) >= 5, len(cards))

            page.click("#tabPractice")
            expect(page.locator("#deckBody")).to_be_visible()
            first = page.evaluate("D_CARDS[D_IDX].card_id")
            _move(page, best[first])
            expect(page.locator("#deckNext")).to_be_visible(timeout=30000)
            text = page.locator("#deckFeedback").inner_text()
            ok("playing a card's move on the page solves it", "Solved" in text, text)
            page.screenshot(path=str(shots / f"{mode}-practice.png"), full_page=True)

            app.stop()
            app.start()
            page.reload()
            page.click("#tabPractice")
            if mode == "server":            # this mode asks who you are again
                page.click("#tabAnalysis")
                page.fill("#username", PLAYER)
                page.click("#search button[type=submit]")
                expect(page.locator("#pname")).to_contain_text(PLAYER)
                page.click("#tabPractice")
            expect(page.locator("#deckBody")).to_be_visible()
            due = page.evaluate("D_CARDS.map(c => c.card_id)")
            ok("a server restart keeps progress", due and first not in due, (first, due))

            uuid = report["games"][0]["uuid"]
            r = requests.get(app.url + "/api/review", params={"username": PLAYER, "uuid": uuid}, timeout=60)
            ok("a game review works", r.ok and len(r.json().get("moves", [])) > 10, r.text[:200])

            page.set_viewport_size({"width": 375, "height": 780})
            wide = page.evaluate("document.documentElement.scrollWidth")
            ok("fits a phone screen", wide <= 375, f"{wide}px wide")
            page.screenshot(path=str(shots / f"{mode}-phone.png"))

        with site_context(browser, app.url) as context:
            page = context.new_page()
            page.goto(app.url)
            page.click("#tabPractice")
            # Wait for the "no cards" message, which replaces "loading" once the deck is read.
            empty = page.evaluate("Object.assign(document.createElement('div'), "
                                  "{innerHTML: DECK_EMPTY}).textContent")
            expect(page.locator("#deckEmpty")).to_have_text(empty)
            ok("another visitor's browser starts empty", not page.locator("#deckBody").is_visible())

        replies = _own_moves(app, mode, cards)
        wrong = [(san, d.get("cls"), d.get("detail")) for san, d in replies if not d.get("correct")]
        ok(f"every card accepts its own move ({len(cards)} cards)", not wrong,
           f"{len(wrong)} wrong: {wrong[:5]}")
        if mode == "browser":
            ok("the server stored nothing about players", not app.db.exists())
    except AssertionError as e:             # an `expect`, an outside request or a page error
        ok("the page behaves", False, e)
    finally:
        app.stop()
    log = app.log.read_text().strip()
    ok("the server log is empty", not log, log[-400:])
    return ok.failed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", choices=("browser", "server", "both"), default="both",
                    help="PROGRESS_STORE to test: browser (the live site) or server (a local copy)")
    ap.add_argument("--shots", type=Path, help="where to put screenshots (default: a temporary folder)")
    args = ap.parse_args()

    from chessstats.engine import stockfish_path
    if not stockfish_path():
        print("Stockfish isn't installed, so this can't check the engine features. See README.md.")
        return 2
    shots = args.shots or Path(tempfile.mkdtemp(prefix="verify-shots-"))
    shots.mkdir(parents=True, exist_ok=True)
    if args.mode == "both":     # each mode has its own server, browser and folder
        runs = {mode: subprocess.Popen([sys.executable, __file__, "--mode", mode, "--shots", str(shots)])
                for mode in ("browser", "server")}
        failed = [mode for mode, proc in runs.items() if proc.wait()]
        print(f"FAILED: {', '.join(failed)}" if failed else "Both modes passed")
        return 1 if failed else 0
    from playwright.sync_api import sync_playwright
    started = time.time()
    with sync_playwright() as pw, tempfile.TemporaryDirectory(prefix="verify-") as tmp:
        browser = pw.chromium.launch()
        failed = run(browser, args.mode, Path(tmp), shots)
        browser.close()
    print(f"[{args.mode}] {'All checks passed' if not failed else f'{failed} FAILED'} in "
          f"{time.time() - started:.0f}s. Look at the screenshots too: {shots}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
