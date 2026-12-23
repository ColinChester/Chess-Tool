"""Tests that static/app.js escapes untrusted text before inserting into innerHTML
and preserves intentional app HTML without double-escaping."""
from __future__ import annotations

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APP_JS = ROOT / "static" / "app.js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is required to execute static/app.js"
)


class _DOMCheckParser(HTMLParser):
    """Collects tags, attributes, and decoded text from rendered HTML fragments."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag.lower(), {k.lower(): v for k, v in attrs}))

    def handle_data(self, data):
        self.text_parts.append(data)

    @property
    def text(self) -> str:
        return "".join(self.text_parts)


def _parse(html: str) -> _DOMCheckParser:
    p = _DOMCheckParser()
    p.feed(html)
    p.close()
    return p


def _assert_safe_html(html: str, expected_text: str | None = None, *, label: str = ""):
    parsed = _parse(html)
    for tag, attrs in parsed.tags:
        assert tag not in ("img", "script", "iframe", "svg"), f"Unexpected <{tag}> in {label}: {html}"
        for attr, val in attrs.items():
            assert not attr.startswith("on"), f"Event handler {attr!r} in {label}: {html}"
            if attr == "href" and val is not None:
                assert not val.strip().lower().startswith("javascript:"), (
                    f"Unsafe javascript: href in {label}: {html}"
                )
    if expected_text is not None:
        assert expected_text in parsed.text, (
            f"Expected text {expected_text!r} not found in decoded text {parsed.text!r} ({label})"
        )


def _run_js(script: str) -> dict:
    """Load static/app.js in a minimal Node DOM stub and run `script`."""
    harness = r"""
const fs = require("fs");
const vm = require("vm");

const elements = new Map();
function makeEl(id) {
  const el = {
    id,
    _innerHTML: "",
    textContent: "",
    value: "",
    src: "",
    checked: false,
    disabled: false,
    dataset: {},
    style: { setProperty() {}, display: "" },
    classList: {
      _set: new Set(),
      add(...cs) { cs.forEach((c) => this._set.add(c)); },
      remove(...cs) { cs.forEach((c) => this._set.delete(c)); },
      toggle(c, f) {
        if (f === undefined) { this._set.has(c) ? this._set.delete(c) : this._set.add(c); return this._set.has(c); }
        f ? this._set.add(c) : this._set.delete(c);
        return f;
      },
      contains(c) { return this._set.has(c); },
    },
    addEventListener() {},
    click() { if (this.onclick) this.onclick(); },
    querySelector() { return makeEl(id + ":q"); },
    querySelectorAll() { return []; },
    appendChild() {},
    remove() {},
    scrollIntoView() {},
    getContext() { return { createLinearGradient: () => ({ addColorStop() {} }) }; },
    parentElement: { style: {}, clientHeight: 170 },
    insertAdjacentHTML(pos, html) {
      if (pos === "afterbegin") this._innerHTML = html + this._innerHTML;
      else this._innerHTML += html;
    },
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return el._innerHTML; },
    set(v) { el._innerHTML = String(v); },
  });
  return el;
}

const document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  },
  querySelector(sel) { return sel.startsWith("#") ? this.getElementById(sel.slice(1)) : null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElementNS() { return makeEl("svg"); },
  documentElement: { style: { setProperty() {} } },
};

const ChartStub = function () { return { destroy() {} }; };
ChartStub.defaults = {
  font: {},
  plugins: { tooltip: {}, legend: { labels: {} } },
  elements: { bar: {} },
};

const ctx = {
  document,
  addEventListener() {},
  Chart: ChartStub,
  location: { search: "" },
  navigator: {},
  localStorage: { getItem: () => null, setItem() {} },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  setTimeout,
  clearTimeout,
  setInterval: () => 1,
  clearInterval() {},
  URLSearchParams,
  encodeURIComponent,
  console,
  Math,
  Number,
  String,
  Array,
  Object,
  Map,
  Set,
  Date,
  Error,
  TypeError,
  Promise,
  JSON,
  parseInt,
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
Promise.resolve(vm.runInContext(process.argv[2], ctx)).then((out) => {
  process.stdout.write(JSON.stringify(out));
}).catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", harness, str(APP_JS), script],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed ({proc.returncode}):\n{proc.stderr}")
    return json.loads(proc.stdout)


def test_escape_helper_handles_special_chars_and_primitives():
    res = _run_js("""(() => ({
      xss: esc('<img src=x onerror=alert(1)>'),
      obrien: esc("O'Brien & Co"),
      quotes: esc('a "b" \\'c\\' & <d>'),
      nul: esc(null),
      undef: esc(undefined),
      zero: esc(0),
      num: esc(42),
    }))()""")
    assert res["xss"] == "&lt;img src=x onerror=alert(1)&gt;"
    assert res["obrien"] == "O&#39;Brien &amp; Co"
    assert res["quotes"] == "a &quot;b&quot; &#39;c&#39; &amp; &lt;d&gt;"
    assert res["nul"] == ""
    assert res["undef"] == ""
    assert res["zero"] == "0"
    assert res["num"] == "42"


def test_xss_payload_is_rendered_as_plain_text_across_views():
    xss = "<img src=x onerror=alert(1)>"
    attr_xss = '" onmouseover="alert(1)'
    js = f"""(async () => {{
      const XSS = {json.dumps(xss)};
      const ATTR = {json.dumps(attr_xss)};

      renderPlayer({{
        username: "u" + XSS,
        name: XSS,
        title: "GM" + ATTR,
        ratings: {{ ["blitz" + XSS]: {{ rating: 1500, best: 1600 }} }},
      }}, 75);

      const skills = [{{
        key: "openings" + ATTR,
        label: "Openings" + XSS,
        score: 60,
        confidence: "high",
        stats: {{ distinct_openings: 3, best_opening: {{ name: XSS, score_pct: 70 }} }},
      }}];
      renderSkills(skills);
      renderOpenings({{
        stats: {{
          best_opening: {{ name: XSS }},
          worst_opening: null,
          top_families: [{{ name: XSS, games: 5, score_pct: 70, avg_accuracy: 85 }}],
        }},
      }});
      renderTips([{{
        skill: "Openings" + XSS,
        priority: "high" + ATTR,
        text: "Weakest opening: " + XSS,
        rationale: ["Because " + XSS],
        steps: ["Study " + XSS],
      }}]);
      openTip(0);
      const tipExtra = $("modalExtra").innerHTML;
      const tipInterp = $("modalInterp").innerHTML;
      const tipImprove = $("modalImprove").innerHTML;

      renderFocus({{
        status: "improving",
        label: "Blunder" + XSS,
        if_then: "Check " + XSS,
        baseline_per_game: 1.5,
        current_per_game: 0.5,
        games_since_start: 4,
        recent_wins: ["Down on " + XSS],
      }});

      DETAILS = {{
        openings: {{
          label: "Openings",
          engine_required: false,
          move15: {{ both: 0.2, white: 0.3, black: 0.1 }},
          white_openings: [{{ name: XSS, games: 3, win: 50, draw: 25, lose: 25 }}],
          black_openings: [],
          specific_tips: [{{ color: "White", name: XSS, games: 3, score_pct: 60, text: "Play " + XSS }}],
          popular_openings: [{{ name: XSS, status: "good", text: "Strong " + XSS }}],
          interpretation: [{{ status: "good", title: "Title " + XSS, text: "Text " + XSS }}],
          how_to_improve: ["Improve " + XSS],
        }},
        endgames: {{
          label: "Endgames",
          engine_required: false,
          summary: {{ reached: 1, winning_conversion: 100, equal_hold: 0, losing_save: 0, cats: {{}} }},
          notable: [
            {{ type: "saved", opening: XSS, entry: -2.0, result: "draw", url: "javascript:alert(1)" }},
            {{ type: "threw_win", opening: XSS, entry: 2.0, result: "loss", url: "https://chess.com/g" + ATTR }},
          ],
          interpretation: [],
          how_to_improve: [],
        }},
      }};
      openDetail("openings");
      const opExtra = $("modalExtra").innerHTML;
      const opInterp = $("modalInterp").innerHTML;
      const opImprove = $("modalImprove").innerHTML;

      openDetail("endgames");
      const egExtra = $("modalExtra").innerHTML;

      renderGames([{{
        uuid: "id" + ATTR,
        result: "win",
        color: "white",
        opening_name: XSS,
        time_class: "blitz" + XSS,
        user_rating: 1500,
        opp_rating: 1500,
        end_time: Date.now() / 1000 - 60,
      }}]);

      LAST_REPORT = {{ player: {{ username: XSS }}, skills }};
      renderPersonal();

      renderGuide([{{
        icon: "♙",
        title: "Guide " + XSS,
        blurb: "Blurb " + XSS,
        items: ["Item " + XSS],
      }}]);

      P_DRILLS = [{{
        fen: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        side: "white",
        theme: "T",
        prompt: "Prompt " + XSS,
        hint: "Hint " + XSS,
        principle: "Principle " + XSS,
      }}];
      loadDrill(0);
      const drillPrompt = $("drillPrompt").innerHTML;
      $("drillHint").click();
      const drillHint = $("drillFeedback").innerHTML;
      renderDrillFeedback({{
        cls: "Good",
        played_san: "e4" + XSS,
        best_san: "d4" + XSS,
        best_uci: "d2d4",
        played_uci: "e2e4",
        eval_after: 30,
        comment: "Comment " + XSS,
      }}, P_DRILLS[0], true);
      const drillFb = $("drillFeedback").innerHTML;

      D_CARDS = [{{
        card_id: "a".repeat(40),
        fen: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        side: "white",
        prompt: "Card " + XSS,
        played_san: "e4" + XSS,
        hints: ["Hint " + XSS],
      }}];
      loadCard(0);
      const deckPrompt = $("deckPrompt").innerHTML;
      $("deckHint").click();
      const deckHints = $("deckHints").innerHTML;
      renderCardFeedback({{
        correct: false,
        cls: "Mistake",
        played_san: "e4" + XSS,
        best_san: "d4" + XSS,
        comment: "Card comment " + XSS,
        what: "What " + XSS,
        next_due_days: 1,
      }}, D_CARDS[0]);
      const deckFb = $("deckFeedback").innerHTML;

      sNote("Error: " + XSS);
      const sFbNote = $("sFeedback").innerHTML;
      renderSandboxFeedback({{
        san: "e4" + XSS,
        played_san: "e4" + XSS,
        cls: "Good",
        graded: true,
        eval_after: 25,
        comment: "Sandbox " + XSS,
        best_line: ["e4" + XSS, "e5"],
      }}, true);
      const sFbGrade = $("sFeedback").innerHTML;

      renderKeyMoments([{{
        kind: "mistake",
        title: "Moment " + XSS,
        move_no: 1,
        side: "w",
        san: "Qh5" + XSS,
        ply: 3,
        fen_before: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
      }}]);
      const kmHtml = $("keymoments").innerHTML;

      REVIEW = {{
        moves: [{{
          ply: 1, move_no: 1, side: "w", san: "e4" + XSS, uci: "e2e4",
          cls: "Good", eval: 20, is_user: true,
          fen: "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
          explanation: "Expl " + XSS,
          best_line: ["e4" + XSS],
        }}],
      }};
      renderMoveInfo(REVIEW.moves[0]);
      const moveInfoHtml = $("moveinfo").innerHTML;

      // Test openReview title & error message escaping via mocked fetch
      fetch = async () => ({{
        ok: true,
        json: async () => ({{
          white: {{ username: XSS }},
          black: {{ username: "bob" + ATTR }},
          opening_name: XSS,
          depth: 14,
          acpl: 25,
          summary: {{ Good: 1 }},
          moves: REVIEW.moves,
          key_moments: [],
          initial_eval: 0,
        }}),
      }});
      await openReview("u1");
      const reviewTitleOk = $("reviewtitle").innerHTML;

      fetch = async () => ({{
        ok: false,
        json: async () => ({{ detail: "Review error: " + XSS }}),
      }});
      await openReview("u1");
      const reviewErr = $("movelist").innerHTML;

      // Test sandbox FEN attribute injection
      drawBoard($("sboard"), {{ a1: '"' }}, {{}});
      const boardHtml = $("sboard").innerHTML;

      // Test coachHtml, praiseHtml, showMoment, gradeRetry, submitDrill, submitCard, tactics detail, deep/warm badges, move list, summary, sandbox history
      const coachOut = coachHtml({{
        cause_label: "Hanging piece" + XSS,
        kind: "content",
        also: ["Clock" + XSS],
        swing: "Swing " + XSS,
        what: "What " + XSS,
        why: "Why " + XSS,
        missed: "Missed " + XSS,
        better: "Better " + XSS,
        ask: "Ask " + XSS,
        evals: "Eval " + XSS,
      }});
      const praiseOut = praiseHtml({{
        labels: ["Fork" + XSS],
        headline: "Great " + XSS,
        why: "Because " + XSS,
        line: "Line " + XSS,
        alt: "Alt " + XSS,
        evals: "Eval " + XSS,
      }});

      REVIEW.key_moments = [
        {{
          kind: "good",
          cls: "Brilliant",
          title: "Brilliant " + XSS,
          ply: 1,
          move_no: 1,
          side: "w",
          san: "e4",
          fen_before: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        }},
        {{
          kind: "mistake",
          cls: "Mistake",
          title: "Mistake " + XSS,
          ply: 1,
          move_no: 1,
          side: "w",
          san: "e4" + XSS,
          best_san: "d4" + XSS,
          best_uci: "d2d4",
          fen_before: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
          coach: {{ ask: "Hint " + XSS }},
        }},
      ];
      showMoment(0);
      const momentGood = $("moveinfo").innerHTML;
      showMoment(1);
      const momentErr = $("moveinfo").innerHTML;
      $("kmHint").click();
      const momentHint = $("retryFb").innerHTML;

      fetch = async () => ({{ ok: false, json: async () => ({{ detail: "Retry err: " + XSS }}) }});
      await gradeRetry(REVIEW.key_moments[1], "e2e4");
      const retryErr = $("retryFb").innerHTML;

      fetch = async () => ({{ ok: false, json: async () => ({{ detail: "Drill err: " + XSS }}) }});
      await submitDrill("e2e4");
      const drillErr = $("drillFeedback").innerHTML;

      fetch = async () => ({{ ok: false, json: async () => ({{ detail: "Card err: " + XSS }}) }});
      await submitCard("e2e4");
      const cardErr = $("deckFeedback").innerHTML;

      showDeepProgress({{ status: "running", cached: XSS, total: 10 }});
      const deepBadge = $("deepbadge").innerHTML;

      renderMoveList([{{ ply: 1, move_no: 1, side: "w", cls: "Good" + ATTR, san: "e4" + XSS }}]);
      const movelistHtml = $("movelist").innerHTML;

      pushSHistory({{ san: "e4" + XSS, uci: "e2e4", graded: true, cls: "Good" + ATTR }}, "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1 0 1", true);
      const sHistHtml = $("sHistory").innerHTML;

      return {{
        pname: $("pname").innerHTML,
        pratings: $("pratings").innerHTML,
        skills: $("skills").innerHTML,
        openings: $("openings").innerHTML,
        tips: $("tips").innerHTML,
        tipExtra, tipInterp, tipImprove,
        focusHabit: $("focusHabit").innerHTML,
        opExtra, opInterp, opImprove, egExtra,
        gameslist: $("gameslist").innerHTML,
        practicePersonal: $("practicePersonal").innerHTML,
        guide: $("guide").innerHTML,
        drillPrompt, drillHint, drillFb,
        deckPrompt, deckHints, deckFb,
        sFbNote, sFbGrade, kmHtml, moveInfoHtml,
        reviewTitleOk, reviewErr, boardHtml,
        coachOut, praiseOut, momentGood, momentErr, momentHint,
        retryErr, drillErr, cardErr, deepBadge, movelistHtml, sHistHtml,
      }};
    }})()"""
    res = _run_js(js)
    for key, html in res.items():
        if key == "boardHtml":
            _assert_safe_html(html, label=key)
        else:
            _assert_safe_html(html, expected_text=xss, label=key)
    # Confirm intentional markup in pname and personalcard is preserved
    assert "<small" in res["pname"]
    assert "<b>" in res["practicePersonal"]
    assert 'href="https://chess.com/g&quot;' in res["egExtra"]


def test_obrien_and_co_displays_without_double_escaping():
    name = "O'Brien & Co"
    res = _run_js(f"""(() => {{
      const NAME = {json.dumps(name)};
      renderPlayer({{ username: "obrien", name: NAME, title: "FM", ratings: {{}} }}, 80);
      const skills = [{{
        key: "openings", label: "Openings", score: 65, confidence: "high",
        stats: {{ distinct_openings: 1, best_opening: {{ name: NAME, score_pct: 65 }} }},
      }}];
      renderSkills(skills);
      renderOpenings({{
        stats: {{
          best_opening: {{ name: NAME }}, worst_opening: null,
          top_families: [{{ name: NAME, games: 4, score_pct: 65, avg_accuracy: 80 }}],
        }},
      }});
      renderTips([{{ skill: "Openings", priority: "medium", text: "Play " + NAME }}]);
      LAST_REPORT = {{ player: {{ username: NAME }}, skills }};
      renderPersonal();
      return {{
        pname: $("pname").innerHTML,
        skills: $("skills").innerHTML,
        openings: $("openings").innerHTML,
        tips: $("tips").innerHTML,
        personal: $("practicePersonal").innerHTML,
      }};
    }})()""")
    for key, html in res.items():
        assert "&amp;amp;" not in html and "&amp;#39;" not in html, f"Double escaped in {key}: {html}"
        parsed = _parse(html)
        assert name in parsed.text, f"{name!r} missing from decoded text in {key}: {parsed.text!r}"
