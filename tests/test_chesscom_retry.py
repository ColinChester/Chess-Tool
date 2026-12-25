"""chess.com can be slow or flaky: the client waits longer and retries once."""
import json

import pytest
import requests

from chessstats import chesscom


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload or {"ok": True}

    def iter_content(self, size):
        yield json.dumps(self._payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")


def _client(monkeypatch, outcomes):
    c = chesscom.ChessComClient()
    calls = []

    def fake_get(url, timeout, stream):
        calls.append(timeout)
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(c.session, "get", fake_get)
    monkeypatch.setattr(chesscom.time, "sleep", lambda s: None)
    return c, calls


def test_waits_longer_than_twenty_seconds(monkeypatch):
    c, calls = _client(monkeypatch, [_Resp()])
    c._get("https://x")
    assert len(calls) == 1
    connect, read = calls[0]
    assert read >= 60


def test_retries_once_after_a_timeout(monkeypatch):
    c, calls = _client(monkeypatch, [requests.ReadTimeout("slow"), _Resp()])
    assert c._get("https://x") == {"ok": True}
    assert len(calls) == 2


def test_retries_once_after_a_server_error(monkeypatch):
    c, calls = _client(monkeypatch, [_Resp(520), _Resp()])
    assert c._get("https://x") == {"ok": True}
    assert len(calls) == 2


def test_gives_up_with_a_plain_message_after_two_timeouts(monkeypatch):
    c, calls = _client(monkeypatch, [requests.ReadTimeout("a"), requests.ReadTimeout("b")])
    with pytest.raises(chesscom.ChessComSlow) as e:
        c._get("https://x")
    assert "chess.com" in str(e.value) and "slow" in str(e.value).lower()
    assert len(calls) == 2


def test_not_found_is_not_retried(monkeypatch):
    c, calls = _client(monkeypatch, [_Resp(404)])
    with pytest.raises(chesscom.ChessComError):
        c._get("https://x")
    assert len(calls) == 1
