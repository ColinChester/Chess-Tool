"""Player profile: per-game cause history and the weekly focus habit. Uses a
throwaway SQLite file per test (conftest sets PROFILE_DB) and fake games, so
no engine or network is needed."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app as app_module
from chessstats import profile
from chessstats.engine import GameEval
from tests.test_hosting import USER, api  # noqa: F401  (fixture)

DAY = 86400.0
T0 = 1_700_000_000


def _games(causes_per_game, start=T0, user="Alice"):
    """Record one fake game per dict of cause counts, an hour apart."""
    games, evals = [], {}
    for i, causes in enumerate(causes_per_game):
        uuid = f"g{start + i}"
        games.append(SimpleNamespace(uuid=uuid, end_time=start + i * 3600))
        evals[uuid] = SimpleNamespace(user_causes=dict(causes))
    return profile.record_games(user, games, evals)


def test_record_round_trip_and_upsert(profile_db):
    assert _games([{"hung_piece": 1}, {"missed_fork": 2, "bogus": 5}]) == 2
    assert profile_db.exists()
    # Re-recording the same game replaces it rather than duplicating it.
    _games([{"allowed_fork": 1}])
    import sqlite3
    rows = sqlite3.connect(profile_db).execute(
        "SELECT username, uuid, causes_json FROM games ORDER BY uuid").fetchall()
    assert [r[1] for r in rows] == [f"g{T0}", f"g{T0 + 1}"]
    assert rows[0][0] == "alice"                       # usernames lowercased
    assert rows[0][2] == '{"allowed_fork": 1}'
    assert "bogus" not in rows[1][2]


def test_games_without_eval_are_skipped():
    games = [SimpleNamespace(uuid="a", end_time=T0), SimpleNamespace(uuid="b", end_time=T0)]
    assert profile.record_games("x", games, {"a": SimpleNamespace(user_causes={})}) == 1


def test_profile_off_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("PROFILE_DB", "off")
    assert not profile.enabled()
    assert _games([{"hung_piece": 1}]) == 0
    assert profile.focus_habit("alice") is None
    assert not any(tmp_path.iterdir())


def test_ladder_prefers_basics_over_frequency():
    # missed_fork is the most common, but hung_piece clears the bar and comes first.
    recent = [{"causes": {"missed_fork": 3, "hung_piece": 1}} for _ in range(3)] + \
             [{"causes": {}} for _ in range(5)]
    assert profile.pick_habit(recent) == "hung_piece"          # 3/8 >= 0.25


def test_ladder_falls_back_to_most_common():
    recent = [{"causes": {"late_castle": 1}}] + [{"causes": {"missed_fork": 1}}] * 2 + \
             [{"causes": {}}] * 17
    assert profile.pick_habit(recent) == "missed_fork"
    assert profile.pick_habit([{"causes": {}}]) is None
    assert profile.pick_habit(recent, skip=("missed_fork",)) == "late_castle"


def test_focus_new_habit_has_baseline_and_plan():
    _games([{"ignored_threat": 1}, {"ignored_threat": 1}, {}, {"clock_panic": 1}])
    f = profile.focus_habit("alice", now=T0 + DAY)
    assert f["key"] == "ignored_threat"
    assert f["label"] == "Ignored a threat"
    assert f["baseline_per_game"] == 0.5
    assert f["current_per_game"] is None and f["games_since_start"] == 0
    assert f["status"] == "new"
    assert f["if_then"].startswith("When")
    # The active habit sticks on later calls.
    assert profile.focus_habit("ALICE", now=T0 + 2 * DAY)["key"] == "ignored_threat"
    assert profile.current_habit_key("alice") == "ignored_threat"


def test_every_ladder_cause_has_an_if_then_plan():
    assert set(profile.LADDER) <= set(profile.IF_THEN)


@pytest.mark.parametrize("later, status", [
    ([{"hung_piece": 2}] * 4, "worse"),
    ([{"hung_piece": 1}] * 4, "steady"),
    ([{}, {}, {"hung_piece": 1}, {}], "improving"),
])
def test_focus_status(later, status):
    _games([{"hung_piece": 1}] * 10)                 # baseline 1.0 per game
    profile.focus_habit("alice", now=T0 + DAY)
    _games(later, start=int(T0 + 2 * DAY))
    f = profile.focus_habit("alice", now=T0 + 3 * DAY)
    assert f["status"] == status
    assert f["games_since_start"] == 4


def test_graduation_then_next_habit():
    _games([{"hung_piece": 1, "missed_fork": 1}] * 10)
    assert profile.focus_habit("alice", now=T0 + DAY)["key"] == "hung_piece"
    _games([{"missed_fork": 1}] * 9, start=int(T0 + 2 * DAY))
    f = profile.focus_habit("alice", now=T0 + 3 * DAY)
    assert f["status"] == "improving"                # 9 games: not yet
    _games([{"missed_fork": 1}], start=int(T0 + 4 * DAY))
    f = profile.focus_habit("alice", now=T0 + 5 * DAY)
    assert f["status"] == "graduated" and f["current_per_game"] == 0
    assert any("graduated" in w for w in f["recent_wins"])
    nxt = profile.focus_habit("alice", now=T0 + 6 * DAY)
    assert nxt["key"] == "missed_fork" and nxt["status"] == "new"
    assert any("Hung a piece" in w for w in nxt["recent_wins"])


def test_recent_wins_compare_only_to_own_past():
    _games([{"hung_piece": 1}] * 10)
    profile.focus_habit("alice", now=T0 + DAY)
    _games([{}] * 4, start=int(T0 + 2 * DAY))
    wins = profile.focus_habit("alice", now=T0 + 3 * DAY)["recent_wins"]
    assert wins and len(wins) <= 3
    assert any("from 1 when you started" in w for w in wins)
    assert any("last 4 games" in w for w in wins)
    assert not any("player" in w.lower() for w in wins)


def test_no_history_means_no_focus():
    assert profile.focus_habit("nobody") is None


# -- /api/report wiring --------------------------------------------------------

def _ctx(client_fake):
    parsed = [app_module.parse_game(g, USER) for g in client_fake.games]
    return {"username": USER, "profile": {"username": USER}, "stats": {},
            "parsed": parsed, "limit": 10, "classes": None}


def _evals(parsed):
    out = {}
    for g in parsed:
        ge = GameEval(uuid=g.uuid, user_color="white" if g.user_color else "black",
                      result=g.user_result, time_class=g.time_class)
        ge.user_causes = {"hung_piece": 1}
        out[g.uuid] = ge
    return out


def test_report_includes_focus_with_engine_data(api):  # noqa: F811
    _, fake = api
    ctx = _ctx(fake)
    out = app_module._build_report(ctx, _evals(ctx["parsed"]), T0)
    assert out["focus_habit"]["key"] == "hung_piece"


def test_report_without_engine_has_no_focus(api):  # noqa: F811
    client, _ = api
    r = client.get("/api/report", params={"username": USER, "limit": 5, "engine": "true"})
    assert r.status_code == 200, r.text
    assert r.json()["focus_habit"] is None


def test_report_survives_profile_off_and_errors(api, monkeypatch):  # noqa: F811
    _, fake = api
    ctx = _ctx(fake)
    monkeypatch.setenv("PROFILE_DB", "off")
    assert app_module._build_report(ctx, _evals(ctx["parsed"]), T0)["focus_habit"] is None
    monkeypatch.delenv("PROFILE_DB")

    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(profile, "record_games", boom)
    assert app_module._build_report(ctx, _evals(ctx["parsed"]), T0)["focus_habit"] is None


def test_report_endpoint_with_profile_off(api, monkeypatch):  # noqa: F811
    client, _ = api
    monkeypatch.setenv("PROFILE_DB", "off")
    r = client.get("/api/report", params={"username": USER, "limit": 5})
    assert r.status_code == 200 and r.json()["focus_habit"] is None
