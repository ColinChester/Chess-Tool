"""Own-mistake trainer: cards from the player's games, spaced repetition, and
the /api/trainer endpoints. Engine-free: answers are checked against the
stored engine move (conftest forces Stockfish off)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app as app_module
from chessstats import profile
from chessstats.engine import EngineAnalyzer
from tests.test_profile import T0, _games

DAY = 86400.0

# 1. e4 e5 2. Nf3 Nc6 3. Bc4 d6 — White to move; played 4. d3, best 4. Ng5?! etc.
FEN = "r1bqkbnr/ppp2ppp/2np4/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4"


def _mistake(fen=FEN, played="d2d3", best="f3g5", cause="missed_fork", **kw):
    m = {"ply": 7, "fen": fen, "played_uci": played, "played_san": "d3",
         "best_uci": best, "best_san": "Ng5", "loss": 150, "cause": cause,
         "what": "Something was missed.", "ask": "Look for double attacks."}
    m.update(kw)
    return m


# -- store ---------------------------------------------------------------------

def test_add_cards_dedupes_and_skips_missing_best():
    added = profile.add_cards("Alice", [_mistake(), _mistake(),
                                        _mistake(played="a2a3", best_uci=None, best=None)],
                              now=T0)
    assert added == 1
    cards = profile.due_cards("alice", now=T0)
    assert len(cards) == 1
    c = cards[0]
    assert c["card_id"] == profile.card_id(FEN, "d2d3")
    assert c["level"] == 0 and c["due_at"] == T0


def test_add_cards_does_not_reset_existing_schedule():
    profile.add_cards("alice", [_mistake()], now=T0)
    cid = profile.card_id(FEN, "d2d3")
    profile.answer_card("alice", cid, True, now=T0)
    assert profile.add_cards("alice", [_mistake()], now=T0 + 5) == 0
    card = profile.get_card("alice", cid)
    assert card["level"] == 1 and card["due_at"] == T0 + DAY


def test_schedule_advances_resets_and_retires():
    profile.add_cards("alice", [_mistake()], now=T0)
    cid = profile.card_id(FEN, "d2d3")
    now = T0
    for level, days in enumerate(profile.SCHEDULE_DAYS):
        c = profile.answer_card("alice", cid, True, now=now)
        assert c["level"] == level + 1
        assert c["due_at"] == now + days * DAY
        now = c["due_at"]
    # Wrong sends it back to the start, due again in ten minutes.
    c = profile.answer_card("alice", cid, False, now=now)
    assert c["level"] == 0 and c["due_at"] == now + 600
    assert c["last_result"] == "wrong"
    # Answered right at the last step: retired, never due again.
    assert profile.next_schedule(len(profile.SCHEDULE_DAYS), True, now) == (7, None)
    profile.answer_card("alice", cid, True, now=now)          # back to level 1
    for _ in range(len(profile.SCHEDULE_DAYS)):
        profile.answer_card("alice", cid, True, now=now)
    assert profile.get_card("alice", cid)["due_at"] is None
    assert profile.due_cards("alice", now=now + 1000 * DAY) == []


def test_due_cards_put_focus_habit_first():
    other = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"
    profile.add_cards("alice", [_mistake(cause="missed_fork")], now=T0)
    profile.add_cards("alice", [_mistake(fen=other, played="a2a3", best="f1b5",
                                         cause="hung_piece")], now=T0 + 10)
    profile.add_cards("alice", [_mistake(fen=other, played="h2h3", best="f1b5",
                                         cause=None)], now=T0 + 5)
    # No focus habit yet: oldest due first.
    order = [c["cause"] for c in profile.due_cards("alice", now=T0 + 100)]
    assert order == ["missed_fork", None, "hung_piece"]
    _games([{"hung_piece": 1}] * 5)
    assert profile.focus_habit("alice", now=T0 + DAY)["key"] == "hung_piece"
    order = [c["cause"] for c in profile.due_cards("alice", now=T0 + 100)]
    assert order == ["hung_piece", "missed_fork", None]
    assert len(profile.due_cards("alice", limit=2, now=T0 + 100)) == 2
    assert profile.due_cards("alice", now=T0 - 1) == []      # nothing due yet


def test_card_view_hint_ladder():
    profile.add_cards("alice", [_mistake()], now=T0)
    view = profile.card_view(profile.due_cards("alice", now=T0)[0])
    assert view["side"] == "white"
    assert view["prompt"] == "Find a better move than d3."
    assert view["cause_label"] == "Missed a fork"
    assert view["hints"] == ["Look at your knight on f3.", "Look for double attacks.",
                             "The move is Ng5."]
    assert "best_uci" not in view


# -- endpoints -----------------------------------------------------------------

@pytest.fixture
def client():
    return TestClient(app_module.app)


def test_trainer_due_endpoint(client):
    r = client.get("/api/trainer/due", params={"username": "alice"})
    assert r.status_code == 200
    assert r.json() == {"cards": [], "focus": None, "enabled": True}
    profile.add_cards("alice", [_mistake()])
    d = client.get("/api/trainer/due", params={"username": "@Alice", "limit": 5}).json()
    assert [c["card_id"] for c in d["cards"]] == [profile.card_id(FEN, "d2d3")]
    assert d["cards"][0]["hints"][-1] == "The move is Ng5."
    assert client.get("/api/trainer/due", params={"username": "a b"}).status_code == 422
    assert client.get("/api/trainer/due",
                      params={"username": "alice", "limit": 0}).status_code == 422


def test_trainer_answer_endpoint(client):
    profile.add_cards("alice", [_mistake()])
    cid = profile.card_id(FEN, "d2d3")

    r = client.post("/api/trainer/answer", json={"username": "alice", "card_id": cid, "uci": "d2d4"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["correct"] is False and d["graded_by"] == "answer"
    assert d["best_san"] == "Ng5" and d["played_san"] == "d4"
    assert d["next_due_days"] == pytest.approx(600 / DAY, abs=1e-3)

    d = client.post("/api/trainer/answer",
                    json={"username": "Alice", "card_id": cid, "uci": "f3g5"}).json()
    assert d["correct"] is True and d["level"] == 1 and d["retired"] is False
    assert d["next_due_days"] == pytest.approx(1, abs=1e-3)
    assert profile.due_cards("alice") == []


def test_trainer_accepts_the_cards_own_move_when_stockfish_disagrees(client, monkeypatch):
    graded = {"cls": "Mistake", "comment": "c", "coach": {"text": "t"}}
    monkeypatch.setattr(EngineAnalyzer, "create", classmethod(
        lambda cls, *a, **k: SimpleNamespace(grade_move=lambda *a, **k: graded)))
    profile.add_cards("alice", [_mistake()])
    cid = profile.card_id(FEN, "d2d3")
    d = client.post("/api/trainer/answer",
                    json={"username": "alice", "card_id": cid, "uci": "f3g5"}).json()
    assert (d["correct"], d["graded_by"], d["level"]) == (True, "answer", 1)
    assert "cls" not in d and "coach" not in d


def test_trainer_answer_validation(client):
    profile.add_cards("alice", [_mistake()])
    cid = profile.card_id(FEN, "d2d3")
    post = lambda **b: client.post("/api/trainer/answer",
                                   json={"username": "alice", "card_id": cid, "uci": "f3g5", **b})
    assert post(card_id="0" * 40).status_code == 404
    assert post(username="bob").status_code == 404
    assert post(uci="zz99").status_code == 422
    assert post(card_id="nothex").status_code == 422
    r = post(uci="e1e3")                                  # well-formed but illegal
    assert r.status_code == 422
    assert profile.get_card("alice", cid)["level"] == 0   # schedule untouched


def test_trainer_with_profiles_off(client, monkeypatch):
    monkeypatch.setenv("PROFILE_DB", "off")
    assert client.get("/api/trainer/due", params={"username": "alice"}).json()["enabled"] is False
    r = client.post("/api/trainer/answer",
                    json={"username": "alice", "card_id": "0" * 40, "uci": "e2e4"})
    assert r.status_code == 503


def test_report_adds_cards_from_engine_mistakes(monkeypatch):
    from tests.test_hosting import FakeClient, USER
    from tests.test_profile import _ctx, _evals
    fake = FakeClient()
    ctx = _ctx(fake)
    evals = _evals(ctx["parsed"])
    next(iter(evals.values())).user_mistakes_list = [_mistake(), _mistake(best=None, best_uci=None,
                                                                          played="a2a3")]
    app_module._build_report(ctx, evals, T0)
    assert [c["card_id"] for c in profile.due_cards(USER)] == [profile.card_id(FEN, "d2d3")]


def _chunks(n):
    """`n` KB sent without a Content-Length."""
    for _ in range(n):
        yield b" " * 1024


def test_oversized_answer_is_refused(client):
    for content in (_chunks(5), b" " * 4097):
        r = client.post("/api/trainer/answer", content=content)
        assert r.status_code == 413
        assert len(r.content) < 200
    assert client.post("/api/trainer/answer", content=b" " * 4096).status_code == 422  # read, not JSON


def test_bad_answer_names_the_field_without_repeating_it(client):
    r = client.post("/api/trainer/answer",
                    json={"username": "x" * 3000, "card_id": "0" * 40, "uci": "e2e4"})
    assert r.status_code == 422
    assert "username" in r.json()["detail"]
    assert len(r.content) < 200


@pytest.mark.parametrize("name, value", [("PROGRESS_STORE", "browser"), ("PROFILE_DB", "off")])
def test_answer_is_refused_unread_when_profiles_are_off(client, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    r = client.post("/api/trainer/answer", content=_chunks(5))
    assert r.status_code == 503
    assert len(r.content) < 200
