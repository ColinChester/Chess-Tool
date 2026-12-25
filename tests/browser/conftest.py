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
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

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
import socket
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

fd = int(os.environ["TEST_SERVER_FD"])
sock = socket.fromfd(fd, socket.AF_INET, socket.SOCK_STREAM)
os.close(fd)
server = uvicorn.Server(uvicorn.Config("app:app", host="127.0.0.1", log_level="warning"))
server.run(sockets=[sock])
""".strip()


def _in_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def _env_without_stockfish(profile_db_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("STOCKFISH_PATH", None)
    path_parts = env.get("PATH", "").split(os.pathsep)
    cleaned = [p for p in path_parts if p and not (Path(p) / "stockfish").exists()]
    env["PATH"] = os.pathsep.join(cleaned)
    env.pop("PROGRESS_STORE", None)
    env["PROFILE_DB"] = str(profile_db_path)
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


class AppServer:
    """The real FastAPI app in its own process, with Stockfish off. It can be
    stopped and started again on the same port, which a browser sees as the same
    site."""

    def __init__(self, profile_db: Path, **env: str):
        self.port = 0
        self.url = ""
        self.env = {**_env_without_stockfish(profile_db), **env}
        self.proc = None

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", self.port))
            sock.listen(128)
            if self.port == 0:
                self.port = sock.getsockname()[1]
                self.url = f"http://127.0.0.1:{self.port}"
            env = {**self.env, "TEST_SERVER_FD": str(sock.fileno())}
            self.proc = subprocess.Popen(
                [sys.executable, "-c", _SERVER_BOOT],
                cwd=ROOT,
                env=env,
                pass_fds=(sock.fileno(),),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        finally:
            sock.close()
        for _ in range(150):  # up to ~15s for server startup
            try:
                if requests.get(self.url + "/", timeout=0.5).ok:
                    return
            except requests.RequestException:
                pass
            if self.proc.poll() is not None:
                stderr = self.proc.stderr.read() if self.proc.stderr else ""
                raise RuntimeError(
                    f"Server exited during startup ({self.proc.returncode}): {stderr}")
            time.sleep(0.1)
        raise RuntimeError("Server did not become ready in time")

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        if self.proc.stderr:
            self.proc.stderr.close()
        self.proc = None


@contextmanager
def running(server: AppServer) -> Iterator[AppServer]:
    try:
        server.start()
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="session")
def base_url(browser, tmp_path_factory) -> str:
    """The app in the default mode, where the server keeps progress."""
    profile_db = tmp_path_factory.mktemp("browser_profile") / "profiles.sqlite3"
    with running(AppServer(profile_db)) as server:
        yield server.url


@contextmanager
def site_context(browser, base_url: str, **options):
    """A fresh browser profile with external requests stubbed or blocked. Fails
    at the end if a page made an outside request or had an uncaught error."""
    context = browser.new_context(**{"viewport": {"width": 1400, "height": 1000}, **options})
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
    context.on("page", lambda pg: pg.on("pageerror", lambda err: page_errors.append(str(err))))
    try:
        yield context
        assert not blocked_external, f"Unexpected external requests blocked: {blocked_external}"
        assert not page_errors, f"Uncaught page errors: {page_errors}"
    finally:
        context.close()


@pytest.fixture
def page(browser, base_url):
    """Fresh page with external requests stubbed/blocked and pageerror tracking."""
    with site_context(browser, base_url) as context:
        pg = context.new_page()
        pg.goto(base_url)
        yield pg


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
