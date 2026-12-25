"""Client for the chess.com public data API (read-only, no auth required).

Docs: https://www.chess.com/news/view/published-data-api
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List, Optional

import requests

from . import __version__

BASE = "https://api.chess.com/pub"

log = logging.getLogger(__name__)


def user_agent(contact: Optional[str] = None) -> str:
    """User-Agent for chess.com requests.

    chess.com asks API consumers to send a descriptive User-Agent with a way to
    reach them if a script misbehaves; a generic UA can get throttled or
    blocked. Set CHESSCOM_CONTACT (an email address or URL) to include yours.
    """
    if contact is None:
        contact = os.environ.get("CHESSCOM_CONTACT", "").strip()
    ua = f"chess-stats/{__version__}"
    if contact:
        return f"{ua} (contact: {contact})"
    log.warning("CHESSCOM_CONTACT is not set; chess.com requests carry no "
                "contact address. Set it before hosting publicly.")
    return ua


class ChessComError(Exception):
    """Raised when the chess.com API returns an error or a user is not found."""


class ChessComSlow(Exception):
    """Raised when chess.com doesn't answer in time, even after a retry."""


# chess.com usually answers in well under a second, but its game archives can
# take 20-60s when the site is under load. Wait a full minute for a response
# (connecting should still be quick), and retry once before giving up.
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 60.0
RETRY_PAUSE = 2.0


class ChessComClient:
    def __init__(self, timeout: Any = (CONNECT_TIMEOUT, READ_TIMEOUT)):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent(),
            "Accept": "application/json",
        })
        self.timeout = timeout

    # -- low level ---------------------------------------------------------
    def _get(self, url: str) -> Dict[str, Any]:
        resp = self._send(url)
        if resp.status_code == 404:
            raise ChessComError(f"Not found: {url}")
        resp.raise_for_status()
        return resp.json()

    def _send(self, url: str) -> requests.Response:
        """GET with one retry on a timeout, a dropped connection, rate limiting
        (429) or a chess.com server error (5xx, incl. Cloudflare's 52x)."""
        for attempt in (1, 2):
            try:
                resp = self.session.get(url, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as e:
                if attempt == 2:
                    raise ChessComSlow(
                        "chess.com is responding very slowly right now and didn't "
                        "answer in time, even after a retry. Try again in a minute."
                    ) from e
                log.warning("chess.com request failed (%s); retrying: %s", e, url)
            else:
                if attempt == 2 or not (resp.status_code == 429 or resp.status_code >= 500):
                    return resp
                log.warning("chess.com returned %s; retrying: %s", resp.status_code, url)
            time.sleep(RETRY_PAUSE)
        raise AssertionError("unreachable")

    # -- public endpoints --------------------------------------------------
    def profile(self, username: str) -> Dict[str, Any]:
        return self._get(f"{BASE}/player/{username.lower()}")

    def stats(self, username: str) -> Dict[str, Any]:
        return self._get(f"{BASE}/player/{username.lower()}/stats")

    def archives(self, username: str) -> List[str]:
        data = self._get(f"{BASE}/player/{username.lower()}/games/archives")
        return data.get("archives", [])

    def month(self, archive_url: str) -> List[Dict[str, Any]]:
        return self._get(archive_url).get("games", [])

    # -- convenience -------------------------------------------------------
    def recent_games(
        self,
        username: str,
        limit: int = 60,
        time_classes: Optional[List[str]] = None,
        rules: str = "chess",
        until_uuid: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return up to `limit` of the player's most recent finished games,
        stopping early at the game `until_uuid` if it is one of them.

        Walks monthly archives newest-first until enough games are collected.
        Optionally filter by time_class (e.g. ['blitz','rapid']) and rules.
        """
        username = username.lower()
        archives = self.archives(username)
        if not archives:
            raise ChessComError(
                f"No game archives found for '{username}'. "
                "Check the username, or the account may have no public games."
            )

        collected: List[Dict[str, Any]] = []
        for url in reversed(archives):  # newest month first
            games = self.month(url)
            for g in reversed(games):  # newest game first within the month
                if rules and g.get("rules") != rules:
                    continue
                if time_classes and g.get("time_class") not in time_classes:
                    continue
                collected.append(g)
                if len(collected) >= limit or (until_uuid and g.get("uuid") == until_uuid):
                    return collected
        return collected
