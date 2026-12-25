"""Progress kept in the visitor's browser (PROGRESS_STORE=browser), and that the
default mode still leaves it to the server. The reports are made up; the
/api/progress routes, the page and its IndexedDB are real."""
from __future__ import annotations

import copy
import json
import sqlite3
import time

import pytest
from playwright.sync_api import expect

from chessstats import profile, progress
from chessstats.motifs import CAUSES
from tests.browser.conftest import AppServer, running, site_context
from tests.browser.test_report import _make_report
from tests.test_trainer import FEN, _mistake

DAY = 86400
NOW = int(time.time())
FEN2 = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"
FORK = _mistake()                                                       # best f3g5
HUNG = _mistake(fen=FEN2, played="h2h3", best="f1b5", best_san="Bb5", played_san="h3",
                cause="hung_piece")
FORK_ID, HUNG_ID = (progress.card_id(m["fen"], m["played_uci"]) for m in (FORK, HUNG))
NOTE = ("Progress is saved in this browser only. Download a backup to keep it safe. Some "
        "browsers, such as Safari, may delete it after 7 days without a visit.")
XSS = '<img src=x onerror="window.__xss = 1">'
DEEP_POLL = 3       # seconds between the page's questions about a Deep job


# -- fixtures and helpers -----------------------------------------------------------

@pytest.fixture(scope="module")
def site(browser, tmp_path_factory):
    db = tmp_path_factory.mktemp("browser_mode") / "profiles.sqlite3"
    with running(AppServer(db, PROGRESS_STORE="browser")) as server:
        server.profile_db = db
        yield server
        assert not db.exists()          # nothing about a player reached the server's disk


class Visitor:
    """One browser profile. `reports` maps a username to what /api/report says."""

    def __init__(self, context, url):
        self.context, self.url, self.reports = context, url, {}
        context.route("**/api/report*", self._report)
        self.page = self.tab()

    def _report(self, route):
        name = route.request.url.split("username=")[1].split("&")[0]
        route.fulfill(json=self.reports[name.lower()])

    def tab(self):
        page = self.context.new_page()
        page.set_default_timeout(5000)
        page.goto(self.url)
        return page


@pytest.fixture
def visitor(browser, site):
    with site_context(browser, site.url) as context:
        yield Visitor(context, site.url)


def _games(n, causes=None, start=NOW - 10 * DAY, tag="g"):
    return [{"uuid": f"{tag}{i:05}", "end_time": start + i * 60, "causes": dict(causes or {})}
            for i in range(n)]


def _cards(*mistakes):
    cards = []
    for c in progress.card_facts(list(mistakes)):
        view = progress.card_view({**c, "level": 0})
        del view["level"]
        cards.append({**c, **view})
    return cards


def _report(name, games=None, mistakes=(FORK, HUNG)):
    report = _make_report(username=name)
    report["progress_facts"] = None if games is None else {
        "games": games, "cards": _cards(*mistakes)}
    return report


def _analyze(page, name):
    page.locator("#tabAnalysis").click()
    page.locator("#username").fill(name)
    page.locator('#search button[type="submit"]').click()
    expect(page.locator("#pname")).to_contain_text(f"@{name}")


def _stored(page):
    """Everything in the page's database, through its own export."""
    return page.evaluate("BrowserProgress.exportBackup()")


def _until(page, check):
    """Wait until check(everything stored) is true."""
    for _ in range(100):
        if check(_stored(page)):
            return
        page.wait_for_timeout(50)
    raise AssertionError("it was never stored")


def _card(page, cid=FORK_ID, user="alice"):
    return next((c for c in _stored(page)["cards"]
                 if c["card_id"] == cid and c["username"] == user), None)


def _move(page, uci):
    for sq in (uci[:2], uci[2:]):
        page.locator(f'#dboard .sq[data-sq="{sq}"]').click()


def _practice(page):
    page.locator("#tabPractice").click()


def _settled(page):
    """Wait until the report on screen is saved and its focus habit is known."""
    page.evaluate("LAST_REPORT.focusReady")


def _alice(visitor, **kw):
    """Alice's Deep report, saved."""
    visitor.reports["alice"] = _report("Alice", _games(5, {"hung_piece": 1}), **kw)
    _analyze(visitor.page, "Alice")
    _settled(visitor.page)


def _restore(page, backup, raw=None):
    body = raw if raw is not None else json.dumps(backup)
    page.locator("#restoreFile").set_input_files(
        {"name": "b.json", "mimeType": "application/json", "buffer": body.encode()})
    expect(page.locator("#progressStatus")).not_to_be_empty()
    expect(page.locator("#progressStatus")).not_to_have_text("Restoring…")
    return page.locator("#progressStatus").inner_text()


def _backup(**lists):
    return {"format": "chess-stats-progress", "version": 1, "exported_at": NOW,
            "games": [], "cards": [], "habits": [], **lists}


def _bcard(mistake=FORK, user="alice", **kw):
    return {"username": user, **_cards(mistake)[0], "level": 0, "due_at": NOW - 100,
            "last_result": None, "created_at": NOW - 100, "updated_at": NOW - 100, **kw}


def _bhabit(key="hung_piece", started=NOW - 5 * DAY, user="alice", **kw):
    return {"username": user, "habit_key": key, "started_at": started, "baseline_per_game": 0.5,
            "status": "active", "graduated_at": None, "updated_at": started, **kw}


class Held:
    """Holds matching requests until released."""

    def __init__(self, target, pattern):
        self.routes, self.open = [], False
        target.route(pattern, lambda r: r.fallback() if self.open else self.routes.append(r))

    def wait(self, page, n=1):
        for _ in range(100):
            if len(self.routes) >= n:
                return
            page.wait_for_timeout(50)
        raise AssertionError(f"only {len(self.routes)} requests arrived")

    def release(self):
        self.open = True
        while self.routes:
            self.routes.pop(0).fallback()


def _skip_to_deep_poll(page, held):
    """Moves the fake clock to the page's next question about a Deep job and holds
    it there until the question arrives, so a slower poll is noticed."""
    page.clock.pause_at(page.evaluate("Date.now() / 1000") + DEEP_POLL)
    held.wait(page)
    page.clock.resume()


# -- the lists this page shares with the server -------------------------------------------

def test_page_knows_the_same_causes_and_levels_as_the_server(visitor):
    assert sorted(visitor.page.evaluate("CAUSE_KEYS")) == sorted(CAUSES)
    assert visitor.page.evaluate("TOP_LEVEL") == len(progress.SCHEDULE_DAYS) + 1


# -- saving and coming back -------------------------------------------------------------

def test_deep_report_shows_a_habit_and_fills_the_deck(visitor):
    page = visitor.page
    _alice(visitor)
    expect(page.locator("#focusHabit")).to_contain_text("Hung a piece")
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    expect(page.locator("#deckTheme")).to_have_text("Hung a piece")     # focus habit first
    expect(page.locator(".progressnote")).to_have_text(NOTE)
    expect(page.locator("#playerPickRow")).to_be_hidden()
    saved = _stored(page)
    assert {r["username"] for s in ("games", "cards", "habits") for r in saved[s]} == {"alice"}
    assert len(saved["games"]) == 5 and len(saved["cards"]) == 2 and len(saved["habits"]) == 1
    card = _card(page)
    assert card["level"] == 0 and card["last_result"] is None and card["what"] == FORK["what"]
    assert abs(card["due_at"] - time.time()) < 60


def test_quick_report_saves_nothing_and_shows_no_habit(visitor):
    page = visitor.page
    visitor.reports["alice"] = _report("Alice")
    _analyze(page, "Alice")
    _settled(page)
    expect(page.locator("#focusHabit")).to_be_hidden()
    _practice(page)
    expect(page.locator("#deckEmpty")).to_contain_text("Play and analyze a few games")
    assert _stored(page)["games"] == []


def test_progress_survives_a_reload_and_a_server_restart(browser, tmp_path):
    server = AppServer(tmp_path / "profiles.sqlite3", PROGRESS_STORE="browser")
    with running(server), site_context(browser, server.url) as context:
        visitor = Visitor(context, server.url)
        page = visitor.page
        _alice(visitor)
        _practice(page)
        _move(page, "f1b5")
        expect(page.locator("#deckFeedback")).to_contain_text("comes back in 1 day")

        page.reload()
        _practice(page)                 # no report has run in this page
        expect(page.locator("#deckCounter")).to_have_text("Card 1 / 1")

        old = server.proc.pid
        server.stop()
        assert list(tmp_path.iterdir()) == []       # it saved nothing to come back to
        server.start()
        assert server.proc.pid != old
        page.goto(server.url)
        _practice(page)
        expect(page.locator("#deckCounter")).to_have_text("Card 1 / 1")
        _move(page, "f3g5")             # and the new server grades it
        expect(page.locator("#deckFeedback")).to_contain_text("Solved")
        assert _card(page)["level"] == 1 and _card(page, HUNG_ID)["level"] == 1
        _analyze(page, "Alice")
        _settled(page)
        assert len(_stored(page)["habits"]) == 1
        expect(page.locator("#focusHabit")).to_contain_text("Hung a piece")


def test_second_report_keeps_schedules_and_replaces_games(visitor):
    page = visitor.page
    _alice(visitor)
    _practice(page)
    _move(page, "f1b5")
    expect(page.locator("#deckFeedback")).to_contain_text("Solved")
    before = _card(page, HUNG_ID)
    games = _games(6, {"hung_piece": 2})
    visitor.reports["alice"] = _report("ALICE", games)        # same player, other case
    _analyze(page, "ALICE")
    _settled(page)
    after = _stored(page)
    assert _card(page, HUNG_ID) == before and len(after["cards"]) == 2
    assert len(after["games"]) == 6 and len(after["habits"]) == 1
    assert all(g["causes"] == {"hung_piece": 2} for g in after["games"])


def test_wrong_answer_comes_back_in_ten_minutes_by_the_page_clock(visitor):
    """The computer's clock is two years behind."""
    page = visitor.page
    page.clock.install(time=NOW - 730 * DAY)
    page.reload()
    _alice(visitor)
    _practice(page)
    _move(page, "a2a3")
    expect(page.locator("#deckFeedback")).to_contain_text("ten minutes")
    card, now = _card(page, HUNG_ID), page.evaluate("Date.now() / 1000")
    assert card["last_result"] == "wrong" and 590 < card["due_at"] - now <= 600


def test_graduated_habit_then_the_next_one_on_the_next_request(visitor):
    page = visitor.page
    _practice(page)
    _restore(page, _backup(habits=[_bhabit(started=NOW - 20 * DAY)]))
    visitor.reports["alice"] = _report("Alice", _games(12, {"allowed_fork": 1}))
    _analyze(page, "Alice")
    _settled(page)
    expect(page.locator("#focusHabit .fpill")).to_have_text("Graduated")
    assert [h["status"] for h in _stored(page)["habits"]] == ["graduated"]
    _analyze(page, "Alice")
    _settled(page)
    expect(page.locator("#focusHabit .flabel")).to_have_text("Allowed a fork")
    habits = {h["habit_key"]: h["status"] for h in _stored(page)["habits"]}
    assert habits == {"hung_piece": "graduated", "allowed_fork": "active"}


def test_sends_only_the_newest_games_and_habits_the_server_takes(visitor):
    """Records at the largest sizes a backup may hold, which must still fit a request."""
    page = visitor.page
    causes = {k: 1000 for k in CAUSES}
    games = [{"username": "alice", **g, "uuid": g["uuid"].rjust(100, "x")}
             for g in _games(1200, causes)]
    habits = [_bhabit("missed_free_piece", NOW - 100 * DAY + i + 0.123456, status="graduated",
                      graduated_at=NOW - 50 * DAY + i + 0.123456, baseline_per_game=1 / 3)
              for i in range(600)]
    habits.append(_bhabit(started=NOW - 200 * DAY))              # active, and the oldest
    _practice(page)
    assert "1200 games, 0 cards and 601 habits" in _restore(page, _backup(games=games, habits=habits))
    visitor.reports["alice"] = _report("Alice", _games(1, tag="new", start=NOW - 60))
    with page.expect_request("**/api/progress/focus") as sent:
        _analyze(page, "Alice")
    _settled(page)
    body = sent.value.post_data_json
    assert len(body["games"]) == 1000 and len(body["habits"]) == 500
    uuids = {g["uuid"] for g in body["games"]}
    assert "new00000" in uuids and games[-1]["uuid"] in uuids and games[0]["uuid"] not in uuids
    assert [h["status"] for h in body["habits"]].count("active") == 1
    expect(page.locator("#focusHabit .flabel")).to_have_text("Hung a piece")
    saved = _stored(page)
    assert len(saved["games"]) == 1201 and len(saved["habits"]) == 601

    # Its own backup restores in full somewhere else.
    page.evaluate("BrowserProgress.clear('alice')")
    page.reload()
    _practice(page)
    _restore(page, saved)
    again = _stored(page)
    assert {k: again[k] for k in ("games", "cards", "habits")} == {
        k: saved[k] for k in ("games", "cards", "habits")}


# -- players -----------------------------------------------------------------------------

def test_picker_switches_player_and_is_remembered(visitor):
    page = visitor.page
    _alice(visitor)
    visitor.reports["bob"] = _report("Bob", _games(3, {"missed_fork": 1}), mistakes=[FORK])
    _analyze(page, "Bob")
    _settled(page)
    _practice(page)
    picker = page.get_by_label("Player")
    expect(picker).to_have_value("bob")
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 1")
    picker.select_option("alice")
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    page.reload()
    _practice(page)
    expect(picker).to_have_value("alice")
    # Looking someone up without Deep analysis never hides a saved deck.
    visitor.reports["carol"] = _report("Carol")
    _analyze(page, "Carol")
    _practice(page)
    expect(picker).to_have_value("carol")
    assert picker.locator("option").all_inner_texts() == ["alice", "bob", "carol"]
    page.reload()
    _practice(page)
    expect(picker).to_have_value("alice")


def test_answer_that_arrives_after_switching_player(visitor):
    page = visitor.page
    _alice(visitor)
    visitor.reports["bob"] = _report("Bob", _games(3, {"missed_fork": 1}), mistakes=[FORK])
    _analyze(page, "Bob")
    _settled(page)
    _practice(page)
    held = Held(page, "**/api/progress/answer")
    _move(page, "f3g5")
    held.wait(page)
    page.locator("#playerPick").select_option("alice")
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    held.release()
    _until(page, lambda saved: any(c["username"] == "bob" and c["level"] == 1
                                   for c in saved["cards"]))
    assert _card(page, FORK_ID, "alice")["level"] == 0
    expect(page.locator("#deckFeedback")).to_be_empty()
    expect(page.locator("#deckScore")).to_be_empty()
    _move(page, "f1b5")                       # and the new deck isn't stuck
    expect(page.locator("#deckFeedback")).to_contain_text("Solved")


def test_focus_reply_for_an_earlier_report(visitor):
    page = visitor.page
    held = Held(page, "**/api/progress/focus")
    visitor.reports["alice"] = _report("Alice", _games(5, {"hung_piece": 1}))
    visitor.reports["bob"] = _report("Bob")
    _analyze(page, "Alice")
    held.wait(page)
    _analyze(page, "Bob")
    held.release()
    _until(page, lambda saved: len(saved["habits"]) == 1)
    assert _stored(page)["habits"][0]["username"] == "alice"
    expect(page.locator("#focusHabit")).to_be_hidden()


def test_superseded_report_is_still_saved_to_its_player(visitor):
    page = visitor.page
    visitor.reports["alice"] = _report("Alice", _games(5, {"hung_piece": 1}))
    visitor.reports["bob"] = _report("Bob")
    held = Held(page, "**/api/report?username=Alice*")
    page.locator("#username").fill("Alice")
    page.locator('#search button[type="submit"]').click()
    held.wait(page)
    _analyze(page, "Bob")
    held.release()
    _until(page, lambda saved: len(saved["habits"]) == 1)
    expect(page.locator("#pname")).to_contain_text("@Bob")
    assert page.evaluate("lastPlayer()") is None


def test_deep_result_that_arrives_after_another_report(visitor):
    page = visitor.page
    page.clock.install()
    page.reload()
    quick = _report("Alice")
    quick["meta"]["deep"] = {"job": "j1", "status": "running", "total": 5, "cached": 0}
    visitor.reports.update(alice=quick, bob=_report("Bob"))
    page.route("**/api/deep-job*", lambda r: r.fulfill(json={
        "job": "j1", "status": "done", "total": 5, "cached": 5,
        "result": _report("Alice", _games(5, {"hung_piece": 1}))}))
    held = Held(page, "**/api/deep-job*")
    _analyze(page, "Alice")
    _skip_to_deep_poll(page, held)
    _analyze(page, "Bob")
    held.release()
    _until(page, lambda saved: len(saved["habits"]) == 1)
    expect(page.locator("#pname")).to_contain_text("@Bob")


def test_deep_result_fills_an_open_practice_tab(visitor):
    page = visitor.page
    page.clock.install()
    page.reload()
    quick = _report("Alice")
    quick["meta"]["deep"] = {"job": "j1", "status": "running", "total": 5, "cached": 0}
    visitor.reports["alice"] = quick
    held = Held(page, "**/api/deep-job*")
    _analyze(page, "Alice")
    _practice(page)
    expect(page.locator("#deckEmpty")).to_contain_text("Play and analyze")
    _skip_to_deep_poll(page, held)
    held.routes.pop().fulfill(json={
        "job": "j1", "status": "done", "total": 5, "cached": 5,
        "result": _report("Alice", _games(5, {"hung_piece": 1}))})
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    expect(page.locator("#clearBtn")).to_be_enabled()


def test_game_review_waits_for_the_right_habit(visitor):
    page = visitor.page
    held = Held(page, "**/api/progress/focus")
    reviews = []
    page.route("**/api/review*", lambda r: (reviews.append(r.request.url), r.fulfill(
        status=503, json={"detail": "no engine"})))
    visitor.reports["alice"] = {**_report("Alice", _games(5, {"hung_piece": 1})),
                                "time_class_filter": ["blitz", "rapid"]}
    _analyze(page, "Alice")
    held.wait(page)
    page.locator("#gameslist .gamerow button").first.click()
    page.wait_for_timeout(200)
    assert reviews == []
    held.release()
    expect(page.locator("#reviewtitle")).to_have_text("Review failed")
    assert len(reviews) == 1 and "username=Alice" in reviews[0]
    assert reviews[0].endswith("&time_class=blitz%2Crapid&focus=hung_piece")


# -- two tabs -----------------------------------------------------------------------------

def test_two_tabs_asking_for_a_habit_start_only_one(visitor):
    one, two = visitor.page, visitor.tab()
    visitor.reports["alice"] = _report("Alice", _games(5, {"hung_piece": 1}))
    held = [Held(tab, "**/api/progress/focus") for tab in (one, two)]
    for tab, h in zip((one, two), held):
        _analyze(tab, "Alice")
        h.wait(tab)                           # both were sent no habits
    held[0].release()
    _settled(one)
    held[1].release()
    _settled(two)
    habits = _stored(one)["habits"]
    assert len(habits) == 1 and habits[0]["status"] == "active"
    for tab in (one, two):
        expect(tab.locator("#focusHabit .flabel")).to_have_text("Hung a piece")
        assert tab.evaluate("LAST_REPORT.focus_habit.started_at") == habits[0]["started_at"]


@pytest.mark.parametrize("at_once", [True, False])
def test_same_card_answered_in_two_tabs_counts_once(visitor, at_once):
    one, two = visitor.page, visitor.tab()
    _alice(visitor)
    for tab in (one, two):
        _practice(tab)
        expect(tab.locator("#deckCounter")).to_have_text("Card 1 / 2")
    held = Held(two, "**/api/progress/answer")
    if at_once:
        _move(two, "a2a3")
        held.wait(two)
    _move(one, "f1b5")
    expect(one.locator("#deckFeedback")).to_contain_text("comes back in 1 day")
    if not at_once:
        _move(two, "a2a3")
        held.wait(two)
    held.release()
    expect(two.locator("#deckFeedback .unsaved")).to_contain_text("schedule wasn't changed")
    expect(two.locator("#deckFeedback")).not_to_contain_text("ten minutes")
    card = _card(one, HUNG_ID)
    assert card["level"] == 1 and card["last_result"] == "correct"


def _clear(page):
    page.locator("#clearBtn").click()
    page.locator("#clearYes").click()
    expect(page.locator("#progressStatus")).to_contain_text("alice was cleared")


def test_answer_after_clear_does_not_bring_the_card_back(visitor):
    page = visitor.page
    _alice(visitor)
    _practice(page)
    held = Held(page, "**/api/progress/answer")
    _move(page, "f1b5")
    held.wait(page)
    _clear(page)
    with page.expect_response("**/api/progress/answer"):
        held.release()
    page.wait_for_timeout(200)
    assert _stored(page)["cards"] == []


def test_first_focus_reply_after_clear_does_not_start_a_habit(visitor):
    page, other = visitor.page, visitor.tab()
    visitor.reports["alice"] = _report("Alice", _games(5, {"hung_piece": 1}))
    held = Held(other, "**/api/progress/focus")
    _analyze(other, "Alice")
    held.wait(other)                          # sent without any habits
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    _clear(page)
    held.release()
    _settled(other)
    expect(other.locator("#focusHabit")).to_be_hidden()
    saved = _stored(page)
    assert saved["games"] == saved["cards"] == saved["habits"] == []


# -- failures ------------------------------------------------------------------------------

@pytest.mark.parametrize("failure", ["503", "network"])
def test_failed_answer_changes_nothing(visitor, failure):
    page = visitor.page
    _alice(visitor)
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    before = _stored(page)["cards"]
    page.route("**/api/progress/answer", lambda r: r.abort() if failure == "network" else
               r.fulfill(status=503, json={"detail": "Stockfish took too long " + XSS}))
    _move(page, "f1b5")
    expect(page.locator("#deckFeedback .warnnote")).to_contain_text(
        "Stockfish took too long <img" if failure == "503" else "Couldn't get an answer")
    expect(page.locator("#deckFeedback img")).to_have_count(0)
    assert _stored(page)["cards"] == before
    page.unroute("**/api/progress/answer")
    _move(page, "f1b5")                        # the same card can be tried again
    expect(page.locator("#deckFeedback")).to_contain_text("Solved")
    expect(page.locator("#deckNext")).to_have_text("Next card ›")


def test_answer_that_never_comes_can_be_tried_again(visitor):
    page = visitor.page
    page.clock.install()
    page.reload()
    _alice(visitor)
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    before = _stored(page)["cards"]
    held = Held(page, "**/api/progress/answer")
    _move(page, "f1b5")
    held.wait(page)
    page.clock.fast_forward("02:31")
    expect(page.locator("#deckFeedback .warnnote")).to_contain_text("Couldn't get an answer")
    expect(page.locator("#deckNext")).to_have_text("Skip this card ›")
    assert _stored(page)["cards"] == before
    held.open = True
    _move(page, "f1b5")
    expect(page.locator("#deckFeedback")).to_contain_text("Solved")
    expect(page.locator("#deckNext")).to_have_text("Next card ›")
    assert _card(page, HUNG_ID)["level"] == 1


def test_failed_focus_request_keeps_the_games_and_cards(visitor):
    page = visitor.page
    page.route("**/api/progress/focus", lambda r: r.fulfill(
        status=429, json={"detail": "Too many requests."}))
    _alice(visitor)
    expect(page.locator("#focusHabit")).to_contain_text("Too many requests.")
    expect(page.locator("#error")).to_be_hidden()
    saved = _stored(page)
    assert len(saved["games"]) == 5 and len(saved["cards"]) == 2 and saved["habits"] == []


BLOCKED = {
    "throws": "Object.defineProperty(window, 'indexedDB', { get() { throw new Error('off'); } });",
    "missing": "Object.defineProperty(window, 'indexedDB', { value: undefined });",
    "refuses": """IDBFactory.prototype.open = function () {
        const r = {}; setTimeout(() => { r.error = new Error("no"); r.onerror(); }); return r; };""",
}


@pytest.mark.parametrize("how", BLOCKED)
def test_blocked_storage(visitor, how):
    page = visitor.page
    page.add_init_script(BLOCKED[how] + """
        Storage.prototype.getItem = Storage.prototype.setItem = () => { throw new Error("off"); };""")
    page.reload()
    _alice(visitor)
    expect(page.locator("#error")).to_be_hidden()
    expect(page.locator("#skills .skill")).to_have_count(6)
    _practice(page)
    expect(page.locator("#progressProblem")).to_contain_text("can't be saved")
    expect(page.locator("#deckEmpty")).to_contain_text("isn't available")
    expect(page.locator("#drillCounter")).to_contain_text("Position 1")
    assert "Nothing was changed" in _restore(page, _backup(cards=[_bcard()]))


# Storage fills up after `room` more writes.
FULL = """(room) => {
  const put = IDBObjectStore.prototype.put;
  IDBObjectStore.prototype.put = function (...args) {
    if (room-- > 0) return put.apply(this, args);
    throw new DOMException("full", "QuotaExceededError");
  };
}"""


def test_full_storage_saves_all_of_a_report_or_none(visitor):
    page = visitor.page
    page.evaluate(FULL, 6)                     # 5 games and 1 of 2 cards
    _alice(visitor)
    expect(page.locator("#pname")).to_contain_text("@Alice")
    expect(page.locator("#focusHabit")).to_contain_text("can't be saved")
    _practice(page)                            # reading works, but the warning stays
    expect(page.locator("#deckEmpty")).to_contain_text("Play and analyze")
    expect(page.locator("#progressProblem")).to_be_visible()
    saved = _stored(page)
    assert saved["games"] == saved["cards"] == []
    page.reload()                              # there is room again
    _alice(visitor)
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    expect(page.locator("#progressProblem")).to_be_hidden()


def test_answer_that_cannot_be_saved_says_so(visitor):
    page = visitor.page
    _alice(visitor)
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    page.evaluate(FULL, 0)
    _move(page, "f1b5")
    expect(page.locator("#deckFeedback")).to_contain_text("couldn't be saved")
    expect(page.locator("#deckFeedback")).not_to_contain_text("comes back in")
    expect(page.locator("#progressProblem")).to_be_visible()
    assert _card(page, HUNG_ID)["level"] == 0


def test_restore_that_fails_part_way_changes_nothing(visitor):
    page = visitor.page
    _alice(visitor)
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    before = _stored(page)
    page.evaluate(FULL, 2)
    text = _restore(page, _backup(cards=[_bcard(user=f"p{i}") for i in range(4)]))
    assert "Nothing was changed" in text
    after = _stored(page)
    assert all(after[k] == before[k] for k in ("games", "cards", "habits"))


# -- backup, restore and clear -------------------------------------------------------------

def test_backup_file_restores_in_another_browser(visitor, browser, site, tmp_path):
    page = visitor.page
    _alice(visitor)
    visitor.reports["bob"] = _report("Bob", _games(3, {"missed_fork": 1}), mistakes=[FORK])
    _analyze(page, "Bob")
    _settled(page)
    _practice(page)
    _move(page, "f3g5")
    expect(page.locator("#deckFeedback")).to_contain_text("Solved")
    with page.expect_download() as download:
        page.get_by_role("button", name="Download backup").click()
    assert download.value.suggested_filename.startswith("chess-stats-backup-")
    path = tmp_path / "backup.json"
    download.value.save_as(path)
    expect(page.locator("#progressStatus")).to_contain_text("all 2 players")
    saved = _stored(page)
    # Every field of the SQLite tables is in it, for a later move to a database.
    fields = {"games": {"username", "uuid", "end_time", "causes"},
              "habits": {"username", "habit_key", "started_at", "baseline_per_game", "status",
                         "graduated_at"},
              "cards": set("username card_id fen best_uci best_san played_uci played_san cause what "
                           "ask level due_at last_result created_at".split())}
    for store, names in fields.items():
        assert names <= set(json.loads(path.read_text())[store][0])

    with site_context(browser, site.url) as context:
        other = Visitor(context, site.url).page
        _practice(other)
        expect(other.locator("#backupBtn")).to_be_disabled()
        with other.expect_file_chooser() as chooser:
            other.get_by_role("button", name="Restore").click()
        chooser.value.set_files(path)
        expect(other.locator("#progressStatus")).to_contain_text("Backup restored")
        expect(other.locator("#deckCounter")).to_have_text("Card 1 / 2")
        restored = _stored(other)
        assert all(restored[k] == saved[k] for k in fields)
        with other.expect_file_chooser() as chooser:
            other.get_by_role("button", name="Restore").click()
        chooser.value.set_files(path)
        expect(other.locator("#progressStatus")).to_contain_text("already has everything")


def test_restore_keeps_the_later_copy(visitor):
    page = visitor.page
    _practice(page)
    mine = _backup(
        games=[{"username": "alice", "uuid": "g1", "end_time": NOW - 50, "causes": {"hung_piece": 1}}],
        cards=[_bcard(level=2, updated_at=NOW - 50), _bcard(HUNG, level=2, updated_at=NOW - 50)],
        habits=[_bhabit(baseline_per_game=1)])
    _restore(page, mine)
    page.locator("#progressStatus").evaluate("(e) => { e.textContent = ''; }")
    theirs = _backup(
        games=[{"username": "alice", "uuid": "g1", "end_time": NOW - 50, "causes": {}},
               {"username": "alice", "uuid": "g2", "end_time": NOW - 40, "causes": {}}],
        cards=[_bcard(level=5, updated_at=NOW - 90), _bcard(HUNG, level=4, updated_at=NOW - 10)],
        habits=[_bhabit(baseline_per_game=1, status="graduated", graduated_at=NOW - 20,
                        updated_at=NOW - 20)])
    assert "1 games, 1 cards and 1 habits" in _restore(page, theirs)
    assert _card(page)["level"] == 2 and _card(page, HUNG_ID)["level"] == 4
    saved = _stored(page)
    assert [g["causes"] for g in saved["games"]] == [{"hung_piece": 1}, {}]
    assert [h["status"] for h in saved["habits"]] == ["graduated"]


@pytest.mark.parametrize("first", ["here", "backup"])
def test_restore_with_two_active_habits_keeps_the_one_started_first(visitor, first):
    page = visitor.page
    _practice(page)
    old, new = _bhabit("missed_fork", NOW - 9 * DAY), _bhabit("hung_piece", NOW - 2 * DAY)
    bob = _bhabit("late_castle", NOW - DAY, user="bob")
    here, there = (old, new) if first == "here" else (new, old)
    _restore(page, _backup(habits=[here, bob]))
    page.locator("#progressStatus").evaluate("(e) => { e.textContent = ''; }")
    _restore(page, _backup(habits=[there]))
    assert [(h["username"], h["habit_key"]) for h in _stored(page)["habits"]] == [
        ("alice", "missed_fork"), ("bob", "late_castle")]


def test_restore_does_not_count_a_habit_it_drops(visitor):
    page = visitor.page
    _practice(page)
    _restore(page, _backup(habits=[_bhabit("missed_fork", NOW - 9 * DAY)]))
    page.locator("#progressStatus").evaluate("(e) => { e.textContent = ''; }")
    later = _backup(habits=[_bhabit("hung_piece", NOW - 2 * DAY)])
    assert _restore(page, later).startswith("Nothing to restore")
    assert [h["habit_key"] for h in _stored(page)["habits"]] == ["missed_fork"]


def test_backup_message_describes_the_file_not_an_old_list(visitor):
    """Another tab clears or adds players after this one listed them."""
    page, other = visitor.page, visitor.tab()
    _practice(page)
    _restore(page, _backup(cards=[_bcard(), _bcard(user="bob")]))
    expect(page.locator("#backupBtn")).to_be_enabled()
    other.evaluate("BrowserProgress.clear('alice')")
    with page.expect_download():
        page.locator("#backupBtn").click()
    expect(page.locator("#progressStatus")).to_have_text(
        "Backup downloaded. It holds the progress of bob.")
    other.evaluate("BrowserProgress.clear('bob')")
    page.locator("#backupBtn").click()
    expect(page.locator("#progressStatus")).to_have_text("There is no saved progress to back up.")


def _without(record, field):
    return {k: v for k, v in record.items() if k != field}


GAME = {"username": "alice", "uuid": "g1", "end_time": NOW - 50, "causes": {}}
BAD_BACKUPS = {
    "not json": "{", "empty": "", "a list": "[]", "null": "null",
    "another file": {"format": "other"},
    "another version": {**_backup(), "version": 2},
    "no cards": _without(_backup(), "cards"),
    "cards not a list": _backup(cards={"0": _bcard()}),
    "null record": _backup(games=[None]),
    "repeated": _backup(cards=[_bcard(), _bcard()]),
    "upper-case player": _backup(games=[{**GAME, "username": "Alice"}]),
    "player html": _backup(games=[{**GAME, "username": XSS}]),
    "unknown cause": _backup(games=[{**GAME, "causes": {"bogus": 1}}]),
    "proto cause": json.dumps(_backup(games=[{**GAME, "causes": {"__proto__": 1}}])),
    "part of a mistake": _backup(games=[{**GAME, "causes": {"hung_piece": 0.5}}]),
    "game as text": _backup(games=[{**GAME, "end_time": str(NOW)}]),
    "future game": _backup(games=[{**GAME, "end_time": NOW + 9 * DAY}]),
    "odd uuid": _backup(games=[{**GAME, "uuid": "\ud800"}]),
    "future habit": _backup(habits=[_bhabit(started=NOW + 9 * DAY)]),
    "graduated without a time": _backup(habits=[_bhabit(status="graduated")]),
    "active with a time": _backup(habits=[_bhabit(graduated_at=NOW - 5)]),
    "endless baseline": json.dumps(_backup(habits=[_bhabit(baseline_per_game=777)])).replace("777", "1e999"),
    "card without fen": _backup(cards=[_without(_bcard(), "fen")]),
    "short position": _backup(cards=[_bcard(fen="8/8/8 w - - 0 1")]),
    "wide position": _backup(cards=[_bcard(fen="rnbqkbnrr/8/8/8/8/8/8/RNBQKBNR w - - 0 1")]),
    "no kings": _backup(cards=[_bcard(fen="8/8/8/8/8/8/8/8 w - - 0 1")]),
    "position html": _backup(cards=[_bcard(fen=XSS)]),
    "bad move": _backup(cards=[_bcard(best_uci="e2e9")]),
    "bad id": _backup(cards=[_bcard(card_id="x")]),
    "level 8": _backup(cards=[_bcard(level=8)]),
    "level as text": _backup(cards=[_bcard(level="0")]),
    "retired but due": _backup(cards=[_bcard(level=7)]),
    "never due": _backup(cards=[_bcard(due_at=None)]),
    "hint object": _backup(cards=[_bcard(hints=[{"a": 1}])]),
    "four hints": _backup(cards=[_bcard(hints=["a"] * 4)]),
    "long text": _backup(cards=[_bcard(what="x" * 2001)]),
}


def test_bad_backups_change_nothing(visitor):
    page = visitor.page
    _alice(visitor)
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    before = _stored(page)
    good = {"games": [{**GAME, "uuid": "good"}], "habits": [], "cards": [_bcard(user="mallory")]}
    for name, bad in BAD_BACKUPS.items():
        if isinstance(bad, dict):       # good records first, to catch a partial restore
            bad = copy.deepcopy(bad)
            for store, records in good.items():
                if isinstance(bad.get(store), list) and name != "repeated":
                    bad[store] = records + bad[store]
        text = _restore(page, bad, bad if isinstance(bad, str) else None)
        assert text.endswith("Nothing was changed."), name
        page.locator("#progressStatus").evaluate("(e) => { e.textContent = ''; }")
    after = _stored(page)
    assert all(after[k] == before[k] for k in ("games", "cards", "habits"))


def test_backup_from_the_future_blames_the_clock(visitor):
    """A computer whose clock is far behind refuses its own backup; it says why."""
    _practice(visitor.page)
    for bad in ("future game", "future habit"):
        assert "Is the date on this computer right?" in _restore(visitor.page, BAD_BACKUPS[bad])
        visitor.page.locator("#progressStatus").evaluate("(e) => { e.textContent = ''; }")


def test_oversized_backup_is_refused_before_it_is_read(visitor):
    page = visitor.page
    _practice(page)
    page.evaluate("""() => {
      Object.defineProperty(File.prototype, "size", { get: () => BACKUP_MAX_BYTES + 1 });
      File.prototype.text = () => { throw new Error("read"); };
    }""")
    assert "too big" in _restore(page, _backup())


def test_restored_text_is_escaped_and_extra_fields_dropped(visitor):
    page = visitor.page
    _practice(page)
    card = _bcard(what=XSS, ask=XSS, prompt=XSS, hints=[XSS], cause_label=XSS, kind=XSS,
                  played_san="<b>d3</b>", best_san="<b>x</b>", side="black", evil=XSS)
    _restore(page, _backup(cards=[card]))
    expect(page.locator("#deckPrompt")).to_have_text(XSS)
    expect(page.locator("#deckTheme")).to_have_text(XSS)
    expect(page.locator("#deckTurn")).to_contain_text("White to move")      # from the position
    page.locator("#deckHint").click()
    expect(page.locator("#deckHints")).to_contain_text(XSS)
    _move(page, "a2a3")
    expect(page.locator("#deckFeedback")).to_contain_text(XSS)
    expect(page.locator("#deckCard img")).to_have_count(0)
    assert page.evaluate("window.__xss") is None
    assert "evil" not in _card(page)


def test_restored_times_cannot_hide_a_card_or_beat_later_changes(visitor):
    page = visitor.page
    _practice(page)
    _restore(page, _backup(cards=[
        _bcard(updated_at=9e10, created_at=9e10), _bcard(HUNG, due_at=9e10, updated_at=9e10)]))
    now = time.time()
    assert _card(page)["updated_at"] <= now + 5 and _card(page)["created_at"] <= now + 5
    assert _card(page, HUNG_ID)["due_at"] <= now + 90 * DAY + 5
    _move(page, "f3g5")
    expect(page.locator("#deckFeedback")).to_contain_text("comes back in 1 day")
    assert _card(page)["level"] == 1


def test_card_the_server_refuses_can_be_skipped(visitor):
    page = visitor.page
    _practice(page)
    # Passes the page's checks, but Black is in check with White to move.
    odd = _bcard(fen="4k3/8/8/8/8/8/8/K3R3 w - - 0 1", card_id="0" * 40, best_uci="e1e2",
                 due_at=NOW - 500)
    _restore(page, _backup(cards=[odd, _bcard()]))
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    _move(page, "a1a2")
    expect(page.locator("#deckFeedback")).to_contain_text("in check")
    page.get_by_role("button", name="Skip this card").click()
    expect(page.locator("#deckCounter")).to_have_text("Card 2 / 2")
    _move(page, "f3g5")
    expect(page.locator("#deckFeedback")).to_contain_text("Solved")
    page.locator("#deckNext").click()
    expect(page.locator("#deckEmpty")).to_contain_text("1 of 1 solved, 1 skipped")


def test_clear_asks_first_and_only_clears_the_player_shown(visitor):
    page = visitor.page
    _alice(visitor)
    visitor.reports["bob"] = _report("Bob", _games(3, {"missed_fork": 1}), mistakes=[FORK])
    _analyze(page, "Bob")
    _settled(page)
    _practice(page)
    clear = page.get_by_role("button", name="Clear my progress")
    # By keyboard: opening moves to Cancel, and Escape goes back.
    expect(clear).to_be_enabled()
    clear.focus()
    page.keyboard.press("Enter")
    group = page.get_by_role("group", name="Delete the saved games")
    expect(group).to_contain_text("bob")
    expect(page.locator("#clearNo")).to_be_focused()
    page.keyboard.press("Escape")
    expect(group).to_be_hidden()
    expect(clear).to_be_focused()
    page.keyboard.press("Enter")
    # Switching player closes it, so it can't act on someone else.
    page.locator("#playerPick").select_option("alice")
    expect(page.locator("#clearConfirm")).to_be_hidden()
    page.locator("#playerPick").select_option("bob")
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 1")
    clear.click()
    page.locator("#clearYes").click()
    expect(page.locator("#progressStatus")).to_contain_text("bob was cleared")
    expect(page.locator("#progressStatus")).to_be_focused()
    assert {c["username"] for c in _stored(page)["cards"]} == {"alice"}
    expect(page.locator("#focusHabit")).to_be_hidden()
    page.reload()
    _practice(page)
    expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
    expect(page.locator("#playerPickRow")).to_be_hidden()


def test_new_controls_fit_a_phone(browser, site):
    with site_context(browser, site.url, viewport={"width": 360, "height": 740}) as context:
        visitor = Visitor(context, site.url)
        page = visitor.page
        _practice(page)
        long = "a" * 50
        _restore(page, _backup(cards=[_bcard(), _bcard(user=long)]))
        page.locator("#playerPick").select_option(long)
        expect(page.locator("#deckCounter")).to_have_text("Card 1 / 1")
        page.locator("#clearBtn").click()
        assert page.evaluate("document.documentElement.scrollWidth") <= 360
        for sel in ("#playerPick", "#backupBtn", "#restoreBtn", "#clearBtn", "#clearYes", "#clearNo"):
            box = page.locator(sel).bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= 360, sel


# -- server mode ------------------------------------------------------------------------------

def test_server_mode_still_uses_the_server(browser, tmp_path, monkeypatch):
    db = tmp_path / "server.sqlite3"
    monkeypatch.setenv("PROFILE_DB", str(db))
    profile.add_cards("alice", [FORK, HUNG], now=NOW - 100)
    server = AppServer(db)
    with running(server), site_context(browser, server.url) as context:
        visitor = Visitor(context, server.url)
        page = visitor.page
        calls = []
        page.on("request", lambda r: calls.append(r.url))
        report = _make_report(username="Alice")
        report["focus_habit"] = {
            "key": "hung_piece", "label": "Hung a piece", "kind": "process", "if_then": "Look.",
            "baseline_per_game": 1, "current_per_game": None, "games_since_start": 0,
            "started_at": NOW, "status": "new", "recent_wins": []}
        visitor.reports["alice"] = report
        _analyze(page, "Alice")
        expect(page.locator("#focusHabit")).to_contain_text("Hung a piece")
        _practice(page)
        expect(page.locator("#deckCounter")).to_have_text("Card 1 / 2")
        for sel in ("#progressBox", "#playerPickRow"):
            expect(page.locator(sel)).to_be_hidden()
        cid = page.evaluate("D_CARDS[0].card_id")
        _move(page, "f3g5" if cid == FORK_ID else "f1b5")
        expect(page.locator("#deckFeedback")).to_contain_text("comes back in 1 day")
        assert not any("/api/progress/" in u for u in calls)
        assert page.evaluate("indexedDB.databases()") == []
        assert page.evaluate("Object.keys(localStorage)") in ([], ["chessstats.boardSize"])
        page.reload()
        _practice(page)                 # as before, no deck until a report has run
        expect(page.locator("#deckEmpty")).to_contain_text("Play and analyze a few games")
    levels = sqlite3.connect(db).execute("SELECT level FROM cards ORDER BY level").fetchall()
    assert levels == [(0,), (1,)]
