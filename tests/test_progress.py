"""Progress kept in the visitor's browser (PROGRESS_STORE=browser): the shared
rules, the /api/progress routes, and what the server must not keep. `Page`
below does what the real page has to do with the replies."""
from __future__ import annotations

import asyncio
import json
import random
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app as app_module
from chessstats import profile, progress
from chessstats.engine import EngineAnalyzer, GameEval
from chessstats.ratelimit import RateLimiter, group_for
from tests.test_hosting import USER, api  # noqa: F401  (fixture)
from tests.test_trainer import FEN, _mistake

DAY = 86400
T0 = 1_700_000_000
FEN2 = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"


@pytest.fixture
def browser(monkeypatch):
    monkeypatch.setenv("PROGRESS_STORE", "browser")


@pytest.fixture
def client():
    return TestClient(app_module.app)


@pytest.fixture
def clock(monkeypatch):
    """The time the server sees."""
    now = SimpleNamespace(t=float(T0))
    fake = SimpleNamespace(time=lambda: now.t)
    monkeypatch.setattr(app_module, "time", fake)
    monkeypatch.setattr(profile, "time", fake)
    return now


def _game(i, causes=None, end_time=None, mistakes=()):
    """A made-up analysed game: (parsed game, GameEval)."""
    g = SimpleNamespace(uuid=f"g{i:04}", end_time=T0 + i * 3600 if end_time is None else end_time)
    return g, GameEval(uuid=g.uuid, user_causes=dict(causes or {}),
                       user_mistakes_list=list(mistakes))


def _split(pairs):
    return [g for g, _ in pairs], {g.uuid: ev for g, ev in pairs}


class Page:
    """The page's side of browser mode, with every reply passed through JSON."""

    def __init__(self, client, clock):
        self.client, self.clock = client, clock
        self.games, self.cards, self.habits = {}, {}, {}

    def post(self, path, body, status=200):
        r = self.client.post(path, content=json.dumps(body))
        assert r.status_code == status, r.text
        return r.json()

    def apply_report(self, facts):
        facts = json.loads(json.dumps(facts))
        for g in facts["games"]:
            self.games[g["uuid"]] = g
        for c in facts["cards"]:
            self.cards.setdefault(c["card_id"], {
                **c, "level": 0, "due_at": self.clock.t, "created_at": self.clock.t,
                "last_result": None})
        games, habits = list(self.games.values()), list(self.habits.values())
        random.Random(1).shuffle(games)
        random.Random(2).shuffle(habits)
        d = self.post("/api/progress/focus", {"games": games, "habits": habits})
        for h in d["changed_habits"]:
            self.habits[h["habit_key"], h["started_at"]] = h
        return d["focus_habit"]

    def answer(self, cid, uci):
        d = self.post("/api/progress/answer", {"card": self.cards[cid], "uci": uci})
        delay = d["delay_seconds"]
        self.cards[cid].update(level=d["level"],
                               due_at=None if delay is None else self.clock.t + delay,
                               last_result="correct" if d["correct"] else "wrong")
        return d


# -- both modes agree ------------------------------------------------------------

def test_both_modes_give_the_same_habit_wins_and_cards(client, clock, monkeypatch):
    """The same games, reported in batches as a player improves, go through the
    report code in each mode. Every focus reply and the whole deck must match."""
    m1 = _mistake()
    m2 = _mistake(fen=FEN2, played="h2h3", best="f1b5", best_san="Bb5",
                  cause="hung_piece")
    m3 = _mistake(fen=FEN2, played="a2a3", best="f1b5", best_san="Bb5", cause=None)
    skipped = _mistake(played="a2a4", best_uci=None)
    both = {"hung_piece": 1, "missed_fork": 1}
    batches = [
        [_game(i, both, mistakes=[m1, m1] if i == 3 else [skipped]) for i in range(10)],
        [_game(100 + i, {"hung_piece": 2}, mistakes=[m1, m2]) for i in range(4)],
        # Two of these ended in the same second, so the uuid decides the order.
        [_game(200 + i, {"missed_fork": i % 2}, end_time=T0 + 200 * 3600 + i // 2)
         for i in range(8)],
        [_game(300 + i, mistakes=[m3]) for i in range(30)],
        [_game(400 + i, {"allowed_fork": 1}) for i in range(5)],
        [_game(500 + i, {"allowed_fork": 1}) for i in range(12)],
    ]
    page = Page(client, clock)
    seen = []
    for n, batch in enumerate(batches):
        clock.t = batch[-1][0].end_time + 1800.123456
        games, evals = _split(batch)
        for _ in range(2):          # the second look comes after any graduation
            clock.t += 60.5
            monkeypatch.setenv("PROGRESS_STORE", "server")
            server = app_module._update_profile("Alice", games, evals)
            monkeypatch.setenv("PROGRESS_STORE", "browser")
            focus = page.apply_report(app_module._progress_facts("Alice", games, evals))
            assert focus == server
            seen.append((focus["key"], focus["status"]) if focus else (None, "nothing"))
        for cid in list(page.cards):
            uci = "e1e2" if n == 2 else page.cards[cid]["best_uci"]
            clock.t += 7
            monkeypatch.setenv("PROGRESS_STORE", "server")
            old = client.post("/api/trainer/answer",
                              json={"username": "alice", "card_id": cid, "uci": uci})
            assert old.status_code == 200, old.text
            monkeypatch.setenv("PROGRESS_STORE", "browser")
            new = page.answer(cid, uci)
            delay = new.pop("delay_seconds")
            assert new == old.json()
            assert new["next_due_days"] == (None if delay is None else round(delay / DAY, 3))

    assert {s for _, s in seen} >= {"new", "worse", "graduated", "nothing"}
    assert {k for k, _ in seen} == {"hung_piece", "allowed_fork", None}
    monkeypatch.setenv("PROGRESS_STORE", "server")
    assert len(page.cards) == 3
    for cid, card in page.cards.items():
        saved = profile.get_card("alice", cid)
        saved.pop("username")
        assert {k: card[k] for k in saved} == pytest.approx(saved)
    with profile._db() as conn:
        rows = profile._habits(conn, "alice")
    keys = ("habit_key", "started_at", "baseline_per_game", "status", "graduated_at")
    assert sorted(page.habits) == sorted((r["habit_key"], r["started_at"]) for r in rows)
    for r in rows:
        assert page.habits[r["habit_key"], r["started_at"]] == {k: r[k] for k in keys}


def test_focus_does_not_depend_on_the_order_sent(browser, client, clock):
    clock.t = T0 + 100 * DAY
    games = [{"uuid": f"g{i:02}", "end_time": T0 + i // 4,
              "causes": {"hung_piece": 1} if i < 25 else {"missed_fork": 1}}
             for i in range(40)]
    replies = []
    for seed in range(5):
        random.Random(seed).shuffle(games)
        replies.append(client.post("/api/progress/focus", json={"games": games}).json())
    assert all(r == replies[0] for r in replies)
    # The last 20 by (end_time, uuid): five with a hung piece.
    assert replies[0]["focus_habit"]["key"] == "hung_piece"
    assert replies[0]["focus_habit"]["baseline_per_game"] == 0.25


# -- which habit is active ---------------------------------------------------------

def _habit(key="hung_piece", started_at=T0 + DAY, status="active", graduated_at=None, base=1.0):
    return {"habit_key": key, "started_at": started_at, "baseline_per_game": base,
            "status": status, "graduated_at": graduated_at}


def test_server_mode_still_uses_the_newest_row_as_the_active_habit(profile_db):
    profile.record_games("alice", *_split([_game(0, {"hung_piece": 1})]))
    with profile._db() as conn:
        for key, started in (("hung_piece", T0 + 500.0), ("missed_fork", T0 + 100.0)):
            conn.execute("INSERT INTO habits (username, habit_key, started_at, baseline_per_game,"
                         " status) VALUES ('alice', ?, ?, 1.0, 'active')", (key, started))
    assert profile.current_habit_key("alice") == "missed_fork"
    assert profile.focus_habit("alice")["key"] == "missed_fork"


def test_browser_mode_uses_the_habit_started_last(browser, client):
    habits = [_habit("missed_fork", T0 + 500), _habit("hung_piece", T0 + 100)]
    game = {"uuid": "a", "end_time": T0, "causes": {}}
    for sent in (habits, habits[::-1]):
        d = client.post("/api/progress/focus", json={"games": [game], "habits": sent}).json()
        assert d["focus_habit"]["key"] == "missed_fork"
        assert d["changed_habits"] == []


# -- existing SQLite files -----------------------------------------------------------

OLD_DB = """
CREATE TABLE games (username TEXT NOT NULL, uuid TEXT NOT NULL, end_time INTEGER NOT NULL,
    causes_json TEXT NOT NULL, PRIMARY KEY (username, uuid));
CREATE TABLE habits (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL,
    habit_key TEXT NOT NULL, started_at REAL NOT NULL, baseline_per_game REAL NOT NULL,
    status TEXT NOT NULL, graduated_at REAL);
CREATE TABLE cards (username TEXT NOT NULL, card_id TEXT NOT NULL, fen TEXT NOT NULL,
    best_uci TEXT NOT NULL, best_san TEXT, played_uci TEXT NOT NULL, played_san TEXT,
    cause TEXT, what TEXT, ask TEXT, level INTEGER NOT NULL DEFAULT 0, due_at REAL,
    last_result TEXT, created_at REAL NOT NULL, PRIMARY KEY (username, card_id));
INSERT INTO games VALUES ('alice', 'a', 1700000000, '{"hung_piece": 2}'),
    ('alice', 'b', 1700003600, '{}'), ('bob', 'c', 1700000000, '{"missed_fork": 1}');
INSERT INTO habits (username, habit_key, started_at, baseline_per_game, status, graduated_at)
    VALUES ('alice', 'late_castle', 1600000000.5, 0.8, 'graduated', 1690000000.25),
           ('alice', 'hung_piece', 1700001000.5, 1.5, 'active', NULL);
"""


def _old_file(path):
    conn = sqlite3.connect(path)
    conn.executescript(OLD_DB)
    conn.execute("INSERT INTO cards VALUES ('alice', ?, ?, 'f3g5', 'Ng5', 'd2d3', 'd3', "
                 "'missed_fork', 'w', 'a', 3, 1700000500.5, 'correct', 1690000000.5)",
                 (progress.card_id(FEN, "d2d3"), FEN))
    conn.commit()
    conn.close()


def _dump(path):
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def test_existing_file_is_read_and_added_to_without_loss(profile_db):
    _old_file(profile_db)
    before = _dump(profile_db)
    f = profile.focus_habit("alice", now=T0 + DAY)
    assert (f["key"], f["baseline_per_game"], f["games_since_start"]) == ("hung_piece", 1.5, 1)
    assert "Castled late" in f["recent_wins"][0]
    assert profile.due_cards("alice", now=T0 + DAY)[0]["level"] == 3
    assert _dump(profile_db) == before
    app_module._update_profile("alice", *_split([_game(9, {"missed_fork": 1},
                                                       mistakes=[_mistake()])]))
    after = _dump(profile_db)
    assert set(before) < set(after) and len(after) == len(before) + 1    # one new game


def test_browser_mode_leaves_an_existing_file_alone(browser, client, profile_db):
    _old_file(profile_db)
    before = profile_db.read_bytes()
    app_module._update_profile("alice", *_split([_game(9, {"hung_piece": 1})]))
    client.get("/api/trainer/due", params={"username": "alice"})
    client.post("/api/trainer/answer", json={
        "username": "alice", "card_id": progress.card_id(FEN, "d2d3"), "uci": "f3g5"})
    assert profile_db.read_bytes() == before
    assert [p.name for p in profile_db.parent.iterdir()] == [profile_db.name]


# -- the setting -----------------------------------------------------------------------

@pytest.mark.parametrize("value, mode", [
    (None, "server"), ("", "server"), ("server", "server"), ("browser", "browser"),
    (" Browser ", "browser"), ('"><script>', "server")])
def test_page_is_stamped_with_the_mode(client, monkeypatch, value, mode):
    if value is None:
        monkeypatch.delenv("PROGRESS_STORE", raising=False)
    else:
        monkeypatch.setenv("PROGRESS_STORE", value)
    html = client.get("/").text
    head = html[:html.index("</head>")]
    assert head.count(f'<meta name="progress-store" content="{mode}" />') == 1
    assert html.count("progress-store") == 1 and '"><script>' not in html


def test_old_trainer_routes_are_off_in_browser_mode(browser, client):
    r = client.get("/api/trainer/due", params={"username": "alice"})
    assert r.json() == {"cards": [], "focus": None, "enabled": False}
    r = client.post("/api/trainer/answer",
                    json={"username": "alice", "card_id": "0" * 40, "uci": "e2e4"})
    assert r.status_code == 503


def test_new_routes_are_off_in_server_mode(client):
    assert client.post("/api/progress/focus", json={"games": []}).status_code == 503
    assert client.post("/api/progress/answer", json=_answer()).status_code == 503


# -- reports ---------------------------------------------------------------------------

def _deep_ctx(fake):
    parsed = [app_module.parse_game(g, USER) for g in fake.games]
    evals = {g.uuid: GameEval(uuid=g.uuid, user_color="white", result=g.user_result,
                              time_class=g.time_class, user_causes={"hung_piece": 1, "bogus": 3})
             for g in parsed[:4]}
    evals[parsed[0].uuid].user_mistakes_list = [
        _mistake(), _mistake(), _mistake(played="a2a3", best_uci=None)]
    return {"username": USER, "profile": {"username": USER}, "stats": {},
            "parsed": parsed, "limit": 10, "classes": None}, evals


@pytest.mark.parametrize("profile_db_setting", [None, "off"])
def test_browser_report_carries_facts_and_writes_nothing(
        browser, api, monkeypatch, profile_db, profile_db_setting):  # noqa: F811
    if profile_db_setting:
        monkeypatch.setenv("PROFILE_DB", profile_db_setting)
    ctx, evals = _deep_ctx(api[1])
    out = app_module._build_report(ctx, evals, T0)
    assert out["focus_habit"] is None
    facts = out["progress_facts"]
    assert facts["games"] == [
        {"uuid": g.uuid, "end_time": g.end_time, "causes": {"hung_piece": 1}}
        for g in ctx["parsed"][:4]]
    assert facts["cards"] == [{
        "card_id": progress.card_id(FEN, "d2d3"), "fen": FEN, "best_uci": "f3g5",
        "best_san": "Ng5", "played_uci": "d2d3", "played_san": "d3", "cause": "missed_fork",
        "what": "Something was missed.", "ask": "Look for double attacks.",
        "side": "white", "cause_label": "Missed a fork", "kind": "content",
        "prompt": "Find a better move than d3.",
        "hints": ["Look at your knight on f3.", "Look for double attacks.",
                  "The move is Ng5."]}]
    assert not profile_db.exists()
    assert app_module._build_report(ctx, {}, T0)["progress_facts"] is None


def test_server_report_is_unchanged(api):  # noqa: F811
    ctx, evals = _deep_ctx(api[1])
    out = app_module._build_report(ctx, evals, T0)
    assert "progress_facts" not in out and out["focus_habit"]["key"] == "hung_piece"


def test_report_survives_a_problem_with_the_facts(browser, api, monkeypatch):  # noqa: F811
    def boom(*a):
        raise RuntimeError("bad card")
    monkeypatch.setattr(progress, "card_view", boom)
    ctx, evals = _deep_ctx(api[1])
    assert app_module._build_report(ctx, evals, T0)["progress_facts"] is None


def test_shared_reports_hold_nothing_about_a_visitor(
        browser, api, monkeypatch, profile_db, clock):  # noqa: F811
    """One visitor's Deep report, focus and answers, then another's request."""
    client, fake = api
    _, evals = _deep_ctx(fake)
    analyzer = SimpleNamespace(
        max_games=10, timeouts=0, gave_up=False, analyze=lambda games: evals,
        _cache_path=lambda g: SimpleNamespace(exists=lambda: False),
        grade_move=lambda *a, **k: {"cls": "Best", "comment": "", "coach": None})
    monkeypatch.setattr(EngineAnalyzer, "create", classmethod(lambda cls, *a, **k: analyzer))
    runs = []
    monkeypatch.setattr(app_module._BULK, "submit_deep", lambda run, visitor: runs.append(run))
    params = {"username": USER, "limit": 5, "engine": "true"}
    quick = client.get("/api/report", params=params).json()
    assert quick["progress_facts"] is None
    job_id = quick["meta"]["deep"]["job"]
    runs[0]()
    first = client.get("/api/report", params=params).json()
    assert first["progress_facts"]["games"]

    marker = "visitor-secret"
    page = Page(client, clock)
    page.habits["x"] = _habit("late_castle", 1234567.5)
    page.games[marker] = {"uuid": marker, "end_time": T0, "causes": {"late_castle": 1}}
    assert page.apply_report(first["progress_facts"])["key"] == "late_castle"
    cid = next(iter(page.cards))
    page.cards[cid]["what"] = marker
    assert page.answer(cid, "f3g5")["level"] == 1

    assert client.get("/api/report", params=params).json() == first
    job = client.get("/api/deep-job", params={"job": job_id}).json()
    assert job["result"] == first
    for text in (json.dumps(first), json.dumps(job)):
        assert marker not in text and "1234567.5" not in text
        assert "due_at" not in text and '"level"' not in text
    assert not profile_db.exists()


# -- /api/progress/focus --------------------------------------------------------------

def test_focus_reply(browser, client, clock):
    clock.t = T0 + 0.123456
    games = [{"uuid": "a", "end_time": T0 - 5, "causes": {"hung_piece": 1}}]
    d = client.post("/api/progress/focus", json={"games": games, "habits": []}).json()
    new = {"habit_key": "hung_piece", "started_at": T0 + 0.123456, "baseline_per_game": 1.0,
           "status": "active", "graduated_at": None}
    assert d["changed_habits"] == [new]
    assert d["focus_habit"]["key"] == "hung_piece" and d["focus_habit"]["status"] == "new"
    # Sending back what was saved, with the page's own fields, changes nothing.
    again = client.post("/api/progress/focus", json={
        "games": games, "habits": [{**new, "updated_at": 5, "username": "x"}]}).json()
    assert again == {"focus_habit": d["focus_habit"], "changed_habits": []}
    assert client.post("/api/progress/focus", json={"games": []}).json() == {
        "focus_habit": None, "changed_habits": []}


def test_focus_makes_no_claim_about_games_it_was_not_sent(browser, client, clock):
    """With only the newest 1,000 games sent, a habit that graduated before
    them must not be reported as down to 0 per game."""
    clock.t = T0 + 2000 * 3600
    old = _habit("hung_piece", T0 - 9 * DAY, "graduated", T0 - 5 * DAY)
    games = [{"uuid": f"g{i:04}", "end_time": T0 + i * 3600, "causes": {"missed_fork": 1}}
             for i in range(1000)]
    d = client.post("/api/progress/focus", json={"games": games, "habits": [old]}).json()
    assert d["focus_habit"]["key"] == "missed_fork"
    assert not any("Hung a piece" in w for w in d["focus_habit"]["recent_wins"])
    recent = _habit("hung_piece", T0 + DAY, "graduated", T0 + 9 * DAY)
    d = client.post("/api/progress/focus", json={"games": games, "habits": [recent]}).json()
    assert any("Hung a piece" in w for w in d["focus_habit"]["recent_wins"])


def test_focus_counts_a_repeated_game_once(browser, client):
    game = {"uuid": "a", "end_time": T0, "causes": {"hung_piece": 1}}
    other = {"uuid": "b", "end_time": T0, "causes": {}}
    d = client.post("/api/progress/focus", json={"games": [game, game, other]}).json()
    assert d["focus_habit"]["baseline_per_game"] == 0.5


GAME = {"uuid": "a", "end_time": T0, "causes": {"hung_piece": 1}}


@pytest.mark.parametrize("body", [
    "", "nope", "[]", "{}", '{"games": 3}', '{"games": null}',
    {"games": [{**GAME, "uuid": f"g{i}"} for i in range(1001)]},
    {"games": [{**GAME, "uuid": ""}]},
    {"games": [{**GAME, "uuid": "x" * 101}]},
    {"games": [{**GAME, "end_time": -1}]},
    {"games": [{**GAME, "end_time": 10 ** 30}]},
    {"games": [{**GAME, "end_time": "1700000000"}]},
    {"games": [{**GAME, "causes": {"bogus": 1}}]},
    {"games": [{**GAME, "causes": {"hung_piece": -1}}]},
    {"games": [{**GAME, "causes": {"hung_piece": 10 ** 400}}]},
    {"games": [{**GAME, "causes": {"hung_piece": 0.5}}]},
    {"games": [GAME], "habits": [_habit("bogus")]},
    {"games": [GAME], "habits": [_habit(status="paused")]},
    {"games": [GAME], "habits": [_habit(status="graduated")]},
    {"games": [GAME], "habits": [_habit(base=-1)]},
    {"games": [GAME], "habits": [_habit(base=float("inf"))]},
    {"games": [GAME], "habits": [_habit(base=float("nan"))]},
    {"games": [GAME], "habits": [_habit(started_at=float("inf"))]},
    '{"games": [], "habits": [{"habit_key": "hung_piece", "started_at": 1e999, '
    '"baseline_per_game": 1, "status": "active"}]}',
    {"games": [GAME], "habits": [_habit()] * 501},
])
def test_focus_refuses_bad_fields(browser, client, body):
    r = client.post("/api/progress/focus",
                    content=body if isinstance(body, str) else json.dumps(body))
    assert r.status_code == 422, r.text
    assert isinstance(r.json()["detail"], str) and len(r.text) < 300


def test_refusal_does_not_repeat_the_request(browser, client):
    causes = {f"secret{i}": 1 for i in range(20_000)}
    r = client.post("/api/progress/focus", json={"games": [{**GAME, "causes": causes}]})
    assert r.status_code == 422
    assert len(r.text) < 300 and "secret" not in r.text


# -- /api/progress/answer ---------------------------------------------------------------

def _answer(uci="f3g5", **card):
    return {"card": {"card_id": progress.card_id(FEN, "d2d3"), "fen": FEN, "best_uci": "f3g5",
                     "what": "Something was missed.", "level": 0, **card}, "uci": uci}


def _engine(monkeypatch, **result):
    calls = []

    def grade_move(fen, uci, depth):
        calls.append((fen, uci))
        return result
    monkeypatch.setattr(EngineAnalyzer, "create", classmethod(
        lambda cls, *a, **k: SimpleNamespace(grade_move=grade_move)))
    return calls


def test_answer_without_stockfish(browser, client):
    d = client.post("/api/progress/answer", json=_answer()).json()
    assert d == {"correct": True, "played_san": "Ng5", "best_san": "Ng5", "best_uci": "f3g5",
                 "what": "Something was missed.", "graded_by": "answer", "level": 1,
                 "retired": False, "next_due_days": 1.0, "delay_seconds": DAY}
    d = client.post("/api/progress/answer", json=_answer("d2d4", level=4)).json()
    assert (d["correct"], d["level"], d["delay_seconds"]) == (False, 0, 600)
    d = client.post("/api/progress/answer", json=_answer(level=6)).json()
    assert (d["level"], d["retired"], d["delay_seconds"], d["next_due_days"]) == (
        7, True, None, None)


@pytest.mark.parametrize("cls, correct", [
    ("Brilliant", True), ("Best", True), ("Excellent", True), ("Good", True), ("Book", True),
    ("Inaccuracy", False), ("Mistake", False), ("Blunder", False)])
def test_answer_graded_by_stockfish(browser, client, monkeypatch, cls, correct):
    calls = _engine(monkeypatch, cls=cls, comment="c", coach={"text": "t"})
    d = client.post("/api/progress/answer", json=_answer("d2d4", level=2)).json()
    assert calls == [(FEN, "d2d4")]
    assert d["correct"] is correct and d["graded_by"] == "engine"
    assert (d["cls"], d["comment"], d["coach"]) == (cls, "c", {"text": "t"})
    assert (d["level"], d["delay_seconds"]) == ((3, 7 * DAY) if correct else (0, 600))


@pytest.mark.parametrize("cls", ["Inaccuracy", "Mistake", "Blunder"])
def test_the_cards_own_move_is_never_wrong(browser, client, monkeypatch, cls):
    """The card's move comes from a quicker search than the one that grades it,
    so the two can disagree. The page tells the player "The move is Ng5", so
    playing it has to count, and Stockfish's criticism of it isn't shown."""
    calls = _engine(monkeypatch, cls=cls, comment="c", coach={"text": "t"})
    d = client.post("/api/progress/answer", json=_answer("f3g5", level=2)).json()
    assert calls == [(FEN, "f3g5")]
    assert (d["correct"], d["graded_by"], d["level"]) == (True, "answer", 3)
    assert not {"cls", "comment", "coach"} & set(d)


def test_the_cards_own_move_keeps_stockfishs_praise(browser, client, monkeypatch):
    _engine(monkeypatch, cls="Best", comment="Wins a pawn.", coach=None)
    d = client.post("/api/progress/answer", json=_answer("f3g5")).json()
    assert (d["correct"], d["graded_by"], d["cls"], d["comment"]) == (
        True, "engine", "Best", "Wins a pawn.")


def test_answer_promotes_to_a_queen(browser, client):
    fen = "8/P6k/8/8/8/8/7K/8 w - - 0 1"
    d = client.post("/api/progress/answer",
                    json=_answer("a7a8", fen=fen, best_uci="a7a8q")).json()
    assert d["correct"] is True and d["played_san"] == "a8=Q"
    d = client.post("/api/progress/answer",
                    json=_answer("a7a8n", fen=fen, best_uci="a7a8q")).json()
    assert d["correct"] is False


def test_timeout_is_not_a_miss(browser, client, monkeypatch):
    _engine(monkeypatch, error="slow", engine_failed=True, timed_out=True)
    r = client.post("/api/progress/answer", json=_answer("d2d4"))
    assert r.status_code == 503 and "too long" in r.json()["detail"]
    d = client.post("/api/progress/answer", json=_answer("f3g5")).json()
    assert d["correct"] is True


@pytest.mark.parametrize("status, body", [
    (422, _answer(fen="not a position")),
    (422, _answer(fen="8/8/8/8/8/8/8/K7 w - - 0 1")),                     # one king
    (422, _answer(fen=FEN + " " * 100)),
    (422, _answer(fen="4k3/8/8/8/8/8/4R3/4K3 w - - 0 1", best_uci="e2e3")),  # Black in check
    (409, _answer("e1e2", fen=(  # checkmate
        "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"), best_uci="e1e2")),
    (409, _answer("h8g8", fen="7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", best_uci="h8g8")),  # stalemate
    (422, _answer("e1e3")), (422, _answer("zz99")), (422, _answer("f3g5\n")),
    (422, _answer("a1a1")), (422, _answer(best_uci="a1a1")),
    (422, _answer(best_uci="e1e3")), (422, _answer(best_uci="nope")),
    (422, _answer(card_id="nothex")), (422, _answer(card_id="A" * 40)),
    (422, _answer(level=-1)), (422, _answer(level=7)), (422, _answer(level="1")),
    (422, _answer(level=10 ** 50)), (422, _answer(what="x" * 2001)),
    (422, {"uci": "f3g5"}), (422, {"card": None, "uci": "f3g5"}), (422, []),
])
def test_answer_refuses_bad_input_before_stockfish(browser, client, monkeypatch, status, body):
    calls = _engine(monkeypatch, cls="Best", comment="", coach=None)
    r = client.post("/api/progress/answer", json=body)
    assert r.status_code == status, r.text
    assert isinstance(r.json()["detail"], str)
    assert calls == []


def test_old_answer_route_refuses_a_move_that_goes_nowhere(client):
    profile.add_cards("alice", [_mistake()])
    r = client.post("/api/trainer/answer", json={
        "username": "alice", "card_id": progress.card_id(FEN, "d2d3"), "uci": "a1a1"})
    assert r.status_code == 422


# -- limits ---------------------------------------------------------------------------

def test_answers_count_as_engine_calls(browser, client, monkeypatch):
    assert group_for("/api/progress/answer") == "engine"
    assert group_for("/api/progress/focus") == "api"
    monkeypatch.setattr(app_module, "RATE_LIMITER", RateLimiter({"engine": 1, "api": 5}))
    assert client.post("/api/progress/answer", json=_answer()).status_code == 200
    assert client.post("/api/progress/answer", json=_answer()).status_code == 429
    assert client.post("/api/progress/focus", json={"games": []}).status_code == 200


@pytest.mark.parametrize("path", ["/api/progress/focus", "/api/progress/answer"])
def test_oversized_body_is_refused(browser, client, path):
    def chunks():               # no Content-Length
        for _ in range(9):
            yield b" " * (64 * 1024)
    assert client.post(path, content=chunks()).status_code == 413
    assert client.post(path, content=b" " * (512 * 1024 + 1)).status_code == 413
    assert client.post(path, content=b" " * (512 * 1024)).status_code == 422    # read, not JSON


def test_oversized_body_is_not_read_to_the_end(browser):
    from fastapi import Request
    sent = []

    async def receive():
        sent.append(1)
        return {"type": "http.request", "body": b"x" * 100_000, "more_body": True}

    scope = {"type": "http", "method": "POST", "headers": [(b"content-length", b"2")]}
    # In its own thread, because Playwright leaves an event loop running in this one.
    with ThreadPoolExecutor(1) as pool, pytest.raises(HTTPException) as e:
        pool.submit(lambda: asyncio.run(
            app_module._limited_body(Request(scope, receive)))).result()
    assert e.value.status_code == 413
    assert len(sent) == 6


def test_largest_allowed_request_fits_the_body_limit(browser, client):
    games = [{"uuid": f"3b241101-e2bb-4255-8caf-4136c566{i:04}", "end_time": T0 + i,
              "causes": {k: 10 for k in list(progress.LADDER)[:6]}} for i in range(1000)]
    habits = [_habit("hung_piece", T0 + i + 0.123456, "graduated", T0 + i + 0.654321)
              for i in range(500)]
    body = json.dumps({"games": games, "habits": habits})
    assert client.post("/api/progress/focus", content=body).status_code == 200
