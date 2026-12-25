"""Client for the chess.com public data API (read-only, no auth required).

Docs: https://www.chess.com/news/view/published-data-api
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Tuple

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


class ChessComTooLarge(Exception):
    """Raised when a reply is bigger than MAX_REPLY_BYTES."""


# A game takes about 4 KB and a very busy month of play about 3 MB, so ordinary
# players never reach these, even with twenty years of games. Sizes are counted
# after unpacking.
MAX_REPLY_BYTES = 20_000_000        # one reply: about 4,700 games in a month
MAX_SEARCH_BYTES = 50_000_000       # no further month is read after this much


class GameList(list):
    """Raw games, with what it took to find them."""
    size = 0                                    # bytes read
    # The oldest month read ("2026-01") if the search stopped at a limit with
    # older months left, else None.
    searched_back_to: Optional[str] = None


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
        return self._fetch(url)[0]

    def _fetch(self, url: str) -> Tuple[Dict[str, Any], int]:
        """The reply to `url` and its size in bytes."""
        resp, body = self._send(url)
        if resp.status_code == 404:
            raise ChessComError(f"Not found: {url}")
        resp.raise_for_status()
        return json.loads(body), len(body)

    @staticmethod
    def _read(resp: requests.Response) -> bytes:
        """The body, giving up as soon as it is over MAX_REPLY_BYTES."""
        body = bytearray()
        with resp:
            for chunk in resp.iter_content(65536):
                body += chunk
                if len(body) > MAX_REPLY_BYTES:
                    raise ChessComTooLarge("a reply from chess.com was too large to read.")
        return bytes(body)

    def _send(self, url: str) -> Tuple[requests.Response, bytes]:
        """GET with one retry on a timeout, a dropped connection, rate limiting
        (429) or a chess.com server error (5xx, incl. Cloudflare's 52x)."""
        for attempt in (1, 2):
            try:
                resp = self.session.get(url, timeout=self.timeout, stream=True)
                body = self._read(resp)
            except (requests.Timeout, requests.ConnectionError) as e:
                if attempt == 2:
                    raise ChessComSlow(
                        "chess.com is responding very slowly right now and didn't "
                        "answer in time, even after a retry. Try again in a minute."
                    ) from e
                log.warning("chess.com request failed (%s); retrying: %s", e, url)
            else:
                if attempt == 2 or not (resp.status_code == 429 or resp.status_code >= 500):
                    return resp, body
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

    def month(self, archive_url: str) -> GameList:
        data, size = self._fetch(archive_url)
        games = GameList(data.get("games", []))
        games.size = size
        return games

    # -- convenience -------------------------------------------------------
    def recent_games(
        self,
        username: str,
        limit: int = 60,
        time_classes: Optional[List[str]] = None,
        rules: str = "chess",
        until_uuid: Optional[str] = None,
    ) -> GameList:
        """Return up to `limit` of the player's most recent finished games,
        stopping early at the game `until_uuid` if it is one of them.

        Walks monthly archives newest-first until enough games are collected, or
        until it has read MAX_SEARCH_BYTES or meets a month that is too large. Then
        `searched_back_to` says how far it got.
        Optionally filter by time_class (e.g. ['blitz','rapid']) and rules.
        """
        username = username.lower()
        archives = self.archives(username)
        if not archives:
            raise ChessComError(
                f"No game archives found for '{username}'. "
                "Check the username, or the account may have no public games."
            )

        collected = GameList()
        last_read = None
        for url in reversed(archives):  # newest month first
            if collected.size >= MAX_SEARCH_BYTES:
                collected.searched_back_to = last_read
                return collected
            try:
                games = self.month(url)
            except ChessComTooLarge:
                if last_read is None:
                    raise
                collected.searched_back_to = last_read
                return collected
            collected.size += games.size
            last_read = "-".join(url.split("/")[-2:])       # ".../games/2026/01"
            for g in reversed(games):  # newest game first within the month
                if rules and g.get("rules") != rules:
                    continue
                if time_classes and g.get("time_class") not in time_classes:
                    continue
                collected.append(g)
                if len(collected) >= limit or (until_uuid and g.get("uuid") == until_uuid):
                    return collected
        return collected
