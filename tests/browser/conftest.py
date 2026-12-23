"""Fixtures for Playwright browser tests against the real app server.

Boots uvicorn in a separate process on a free port with Stockfish disabled,
chess.com calls blocked, and PROFILE_DB pointed at a temporary file so the
repo's .cache/profiles.sqlite3 is never touched. Outside browser requests
(including Chart.js and Google Fonts) are stubbed or aborted.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent.parent

CHART_STUB_JS = """
window.Chart = function Chart() { return { destroy() {} }; };
window.Chart.defaults = {
  font: {},
  plugins: { tooltip: {}, legend: { labels: {} } },
  elements: { bar: {} },
};
""".strip()

_SERVER_BOOT = """
import os
import uvicorn
import chessstats.chesscom as cc
import chessstats.engine as eng

eng.stockfish_path = lambda: None
eng.EngineAnalyzer.create = classmethod(lambda cls, *a, **k: None)

def _blocked(*args, **kwargs):
    raise RuntimeError("Browser tests must never contact chess.com")

cc.ChessComClient.profile = _blocked
cc.ChessComClient.stats = _blocked
cc.ChessComClient.recent_games = _blocked

uvicorn.run("app:app", host="127.0.0.1", port=int(os.environ["TEST_SERVER_PORT"]), log_level="warning")
""".strip()


def _in_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _env_without_stockfish(profile_db_path: Path, port: int) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("STOCKFISH_PATH", None)
    path_parts = env.get("PATH", "").split(os.pathsep)
    cleaned = [p for p in path_parts if p and not (Path(p) / "stockfish").exists()]
    env["PATH"] = os.pathsep.join(cleaned)
    env.pop("PROGRESS_STORE", None)
    env["PROFILE_DB"] = str(profile_db_path)
    env["TEST_SERVER_PORT"] = str(port)
    # Every test shares one address, so the suite would run into the request limits.
    for budget in ("REPORT", "ENGINE", "API"):
        env[f"RATE_LIMIT_{budget}"] = "0"
    return env


@pytest.fixture(scope="session")
def browser():
    """Launch headless Chromium; skip locally if uninstalled, fail in CI."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        if _in_ci():
            pytest.fail(f"Playwright is required in CI: {exc}")
        pytest.skip("Playwright is not installed (pip install -r requirements-dev.txt)")

    with sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as exc:
            msg = str(exc)
            missing = (
                "Executable doesn't exist" in msg
                or "playwright install" in msg.lower()
                or not Path(pw.chromium.executable_path).exists()
            )
            if missing:
                if _in_ci():
                    pytest.fail(f"Chromium browser missing in CI: {exc}")
                pytest.skip(
                    "Playwright Chromium browser is not installed. "
                    "Run: playwright install chromium"
                )
            raise
        try:
            yield b
        finally:
            b.close()


@pytest.fixture(scope="session")
def base_url(browser, tmp_path_factory) -> str:
    """Boot the real FastAPI app on a free port with Stockfish off."""
    port = _free_port()
    profile_db = tmp_path_factory.mktemp("browser_profile") / "profiles.sqlite3"
    env = _env_without_stockfish(profile_db, port)

    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVER_BOOT],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(150):  # up to ~15s for server startup
            try:
                if requests.get(url + "/", timeout=0.5).ok:
                    break
            except requests.RequestException:
                pass
            if proc.poll() is not None:
                stderr = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"Server exited during startup ({proc.returncode}): {stderr}")
            time.sleep(0.1)
        else:
            raise RuntimeError("Server did not become ready in time")
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if proc.stderr:
            proc.stderr.close()


@pytest.fixture
def page(browser, base_url):
    """Fresh page with external requests stubbed/blocked and pageerror tracking."""
    context = browser.new_context(viewport={"width": 1400, "height": 1000})
    blocked_external: list[str] = []
    page_errors: list[str] = []

    def handle_route(route):
        url = route.request.url
        if url.startswith(base_url) or url.startswith("data:") or url.startswith("blob:"):
            route.continue_()
        elif url.startswith("https://cdn.jsdelivr.net/"):
            route.fulfill(status=200, content_type="application/javascript", body=CHART_STUB_JS)
        elif url.startswith(("https://fonts.googleapis.com/", "https://fonts.gstatic.com/")):
            route.fulfill(status=200, content_type="text/css", body="")
        else:
            blocked_external.append(url)
            route.abort()

    context.route("**/*", handle_route)
    pg = context.new_page()
    pg.on("pageerror", lambda err: page_errors.append(str(err)))
    pg.goto(base_url)
    try:
        yield pg
        assert not blocked_external, f"Unexpected external requests blocked: {blocked_external}"
        assert not page_errors, f"Uncaught page errors: {page_errors}"
    finally:
        context.close()


@pytest.fixture
def stub_report(page) -> Callable[[dict], None]:
    """Intercept /api/report in the browser and return made-up report data."""
    def _stub(payload: dict) -> None:
        page.route(
            "**/api/report*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=__import__("json").dumps(payload),
            ),
        )
    return _stub
