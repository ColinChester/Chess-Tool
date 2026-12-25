"use strict";

const $ = (id) => document.getElementById(id);
const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (v) =>
  v === null || v === undefined ? "" : String(v).replace(/[&<>"']/g, (c) => ESC_MAP[c]);
let radarChart, ratingChart, gaugeChart;

// Mirrors the tokens in style.css (:root) so charts match the page.
const COLORS = {
  good: "#45d08a", warn: "#f2b54a", bad: "#f2706b",
  accent: "#45d08a", accent2: "#6ea8ff", line: "rgba(255,255,255,.07)", muted: "#8a93a5",
  track: "#1f2430", text: "#eef1f6",
};

function setChartDefaults() {
  Chart.defaults.font.family = '"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
  Chart.defaults.font.size = 12;
  Chart.defaults.color = COLORS.muted;
  Chart.defaults.borderColor = COLORS.line;
  Object.assign(Chart.defaults.plugins.tooltip, {
    backgroundColor: "rgba(17,20,27,.96)", borderColor: "rgba(255,255,255,.13)", borderWidth: 1,
    titleColor: COLORS.text, bodyColor: "#c4cad6", padding: 10, cornerRadius: 10,
    titleFont: { weight: "600" }, boxPadding: 4,
  });
  Chart.defaults.elements.bar.borderRadius = 6;
  Chart.defaults.elements.bar.borderSkipped = false;
  Chart.defaults.plugins.legend.labels.usePointStyle = true;
  Chart.defaults.plugins.legend.labels.pointStyle = "rectRounded";
}

function avatarFallback(name) {
  const ch = ((name || "?").trim()[0] || "?").toUpperCase().replace(/[^A-Z0-9]/, "?");
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 72 72"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2a3a33"/><stop offset="1" stop-color="#1a2230"/></linearGradient></defs><rect width="72" height="72" fill="url(#g)"/><text x="36" y="47" text-anchor="middle" font-family="Inter,Arial,sans-serif" font-size="32" font-weight="700" fill="#45d08a">${ch}</text></svg>`;
  return "data:image/svg+xml," + encodeURIComponent(svg);
}

function scoreColor(s) {
  if (s >= 65) return COLORS.good;
  if (s >= 45) return COLORS.warn;
  return COLORS.bad;
}

let VIEW = "analysis";          // "analysis" | "practice" | "board"
let ANALYSIS_STATE = "empty";   // which analysis sub-section is active

function show(id) {
  ANALYSIS_STATE = id;
  ["empty", "loading", "error", "report"].forEach((s) =>
    $(s).classList.toggle("hidden", VIEW !== "analysis" || s !== id)
  );
}

function setView(v) {
  VIEW = v;
  $("practice").classList.toggle("hidden", v !== "practice");
  $("sandbox").classList.toggle("hidden", v !== "board");
  $("tabAnalysis").classList.toggle("active", v === "analysis");
  $("tabPractice").classList.toggle("active", v === "practice");
  $("tabBoard").classList.toggle("active", v === "board");
  show(ANALYSIS_STATE);          // re-applies hidden state for analysis sections
  if (v === "practice") loadPractice();
  if (v === "board") initSandbox();
}

$("tabAnalysis").onclick = () => setView("analysis");
$("tabPractice").onclick = () => setView("practice");
$("tabBoard").onclick = () => setView("board");

$("search").addEventListener("submit", (e) => {
  e.preventDefault();
  setView("analysis");
  runReport();
});

let CURRENT_USER = "";
let LAST_REPORT = null;

/* Waiting messages for slow requests. Each step is [seconds, text]: after that
   many seconds, setText(text) is called. Returns a function that cancels the
   rest. Used so a long wait says what it's waiting on instead of just spinning. */
function slowNotice(setText, steps) {
  const timers = steps.map(([sec, text]) => setTimeout(() => setText(text), sec * 1000));
  return () => timers.forEach(clearTimeout);
}

// A fetch that never reached the server (it's stopped, or the network dropped)
// rejects with a TypeError whose message is browser-specific; say it plainly.
function networkMessage(err) {
  return err instanceof TypeError
    ? "Couldn't reach the Chess Stats server. Is app.py still running?"
    : err.message;
}

async function runReport() {
  const username = $("username").value.trim().replace(/^@/, "");
  if (!username) return;
  CURRENT_USER = username;
  const params = new URLSearchParams({
    username,
    limit: $("limit").value,
  });
  if ($("timeclass").value) params.set("time_class", $("timeclass").value);
  if ($("engine").checked) params.set("engine", "true");

  stopDeepPolling();
  stopStatusPolling();
  const runId = ++REPORT_RUN;
  show("loading");
  $("loadtext").textContent = "Fetching and analyzing games…";
  const cancelNotice = slowNotice((t) => { if (runId === REPORT_RUN) $("loadtext").textContent = t; }, [
    [20, "Still waiting on chess.com. Its game archives are loading slowly right now, "
       + "so this can take a minute or two."],
    [75, "chess.com is very slow right now. If it doesn't answer, the app retries once "
       + "before giving up."],
  ]);

  try {
    const res = await fetch("/api/report?" + params.toString());
    const data = await res.json();
    if (!res.ok) {
      const det = data && data.detail;
      throw new Error(typeof det === "string" ? det
        : Array.isArray(det) ? det.map((e) => e.msg || JSON.stringify(e)).join("; ")
        : "Request failed (" + res.status + ")");
    }
    saveProgress(data);                 // even if superseded: it's still that player's
    if (runId !== REPORT_RUN) return;   // a newer Analyze click superseded this one
    D_PICK = null;                      // Practice follows the new report
    render(data);
    show("report");
    const deep = data.meta && data.meta.deep;
    if (deep && deep.status !== "done") startDeepPolling(deep, runId);
  } catch (err) {
    if (runId !== REPORT_RUN) return;
    $("error").textContent = "⚠ " + networkMessage(err);
    show("error");
  } finally {
    cancelNotice();
  }
}

/* Deep (Stockfish) reports run in the background on the server. The quick
   statistical report is shown right away, and this polls until the deep
   version is ready, then swaps it in. */
let REPORT_RUN = 0;
let deepTimer = null;

function stopDeepPolling() {
  if (deepTimer) { clearTimeout(deepTimer); deepTimer = null; }
  $("deepbadge").classList.add("hidden");
  $("deepbadge").classList.remove("err");
}

function showDeepProgress(s) {
  const badge = $("deepbadge");
  badge.classList.remove("hidden", "err");
  badge.innerHTML = s.status === "queued"
    ? `⏳ Deep (Stockfish) analysis is queued behind other requests… showing the quick report for now.`
    : `⚙ Running Deep (Stockfish) analysis… <b>${esc(s.cached)}/${esc(s.total)}</b> games done. The report will update when it finishes.`;
}

const DEEP_POLL_MS = 3000;
const DEEP_ERROR_LIMIT = 20;     // failed checks in a row (about a minute)

function startDeepPolling(initial, runId) {
  showDeepProgress(initial);
  let errors = 0;
  const stop = (message) => {
    const badge = $("deepbadge");
    badge.classList.remove("hidden");
    badge.classList.add("err");
    badge.textContent = `⚠ ${message} Showing the quick report.`;
  };
  const poll = async () => {
    deepTimer = null;
    try {
      const r = await fetch("/api/deep-job?job=" + encodeURIComponent(initial.job));
      // Too many requests, or trouble at the server: the analysis may still be running.
      if (r.status === 429 || r.status >= 500) throw new Error(r.status);
      const s = await r.json();
      if (r.ok && s.status === "done" && s.result) saveProgress(s.result);
      if (runId !== REPORT_RUN) return;
      if (!r.ok || s.status === "error") {
        stop((s && (s.error || s.detail)) || "Deep analysis failed.");
        return;
      }
      if (s.status === "done" && s.result) {
        stopDeepPolling();
        render(s.result);
        return;
      }
      errors = 0;
      showDeepProgress(s);
    } catch (e) {
      if (runId !== REPORT_RUN) return;
      if (++errors >= DEEP_ERROR_LIMIT) {
        stop("Lost touch with the Deep analysis. Click Analyze to pick it up again.");
        return;
      }
    }
    deepTimer = setTimeout(poll, DEEP_POLL_MS);
  };
  deepTimer = setTimeout(poll, DEEP_POLL_MS);
}

let DETAILS = null;
let detailChart = null;

function render(d) {
  LAST_REPORT = d;
  DETAILS = d.details || {};
  renderPlayer(d.player, d.overall_skill);
  renderRecord(d.overall);
  renderSkills(d.skills);
  renderRadar(d.skills);
  renderRating(d.overall.rating_series);
  renderOpenings(d.skills.find((s) => s.key === "openings"));
  renderFocus(d.focus_habit);
  renderTips(d.tips);
  renderGames(d.games || []);
  startStatusPolling();
  const m = d.meta;
  $("searchnote").classList.toggle("hidden", !m.searched_back_to);
  $("searchnote").textContent = m.searched_back_to
    ? `This account has so many games that the search stopped at ${m.searched_back_to}. Older games aren't included.` : "";
  $("metafoot").textContent =
    `Analyzed ${m.games_analyzed} games · ${d.engine_used ? `Stockfish deep pass on ${m.engine_games} games` : "statistical pass"}` +
    `${m.engine_available && !d.engine_used ? " · Stockfish available (tick “Deep” for engine metrics)" : ""}` +
    ` · data from the chess.com public API.`;
  // record card -> win-rate detail
  const rc = $("recordCard");
  if (rc) rc.onclick = () => openDetail("win_rate");
}

function renderPlayer(p, overall) {
  $("avatar").src = p.avatar || avatarFallback(p.name || p.username);
  const title = p.title ? `<span style="color:var(--accent)">${esc(p.title)}</span> ` : "";
  $("pname").innerHTML = title + (p.name ? `${esc(p.name)} ` : "") + `<small style="color:var(--muted)">@${esc(p.username)}</small>`;
  const r = p.ratings || {};
  $("pratings").innerHTML = Object.entries(r)
    .map(([k, v]) => v.rating ? `<span class="rchip"><span class="rk">${esc(k)}</span><b>${esc(v.rating)}</b>${v.best ? `<small>best ${esc(v.best)}</small>` : ""}</span>` : "")
    .filter(Boolean).join("") || "<span>No published ratings</span>";
  drawGauge(overall);
  $("overallScore").textContent = Math.round(overall);
}

function renderRecord(o) {
  $("record").innerHTML = `
    <div class="recordpill w"><span class="n">${esc(o.wins)}</span><span class="l">Wins</span></div>
    <div class="recordpill d"><span class="n">${esc(o.draws)}</span><span class="l">Draws</span></div>
    <div class="recordpill l"><span class="n">${esc(o.losses)}</span><span class="l">Losses</span></div>
    <div class="recordpill"><span class="n">${esc(o.score_pct)}%</span><span class="l">Score</span></div>`;
}

function fmtStat(skill) {
  const s = skill.stats;
  switch (skill.key) {
    case "time_management":
      if (!s.games_analyzed) return s.note || "";
      return `${s.lost_on_time_pct}% lost on time · ${s.time_scramble_games_pct}% reached time scramble` +
        (s.avg_seconds_per_move != null ? ` · ${s.avg_seconds_per_move}s avg/move` : "");
    case "openings":
      return `${s.distinct_openings} openings played` +
        (s.best_opening ? ` · best: ${s.best_opening.name} (${s.best_opening.score_pct}%)` : "");
    case "endgames":
      if (!s.games_reached_endgame) return s.note || "";
      return `${s.games_reached_endgame} endgames · ${s.endgame_score_pct}% score`;
    case "advantage_capitalization":
      if (!s.qualifying_games) return s.note || "";
      return `Converted ${s.converted_wins}/${s.qualifying_games} better positions (${s.conversion_pct}%)`;
    case "resourcefulness":
      if (!s.qualifying_games) return s.note || "";
      return `Saved ${s.points_saved_games}/${s.qualifying_games} worse positions (${s.save_pct}%)`;
    case "tactics":
      if (s.blunders_per_game != null)
        return `${s.blunders_per_game} blunders · ${s.mistakes_per_game} mistakes per game`;
      return (s.avg_accuracy != null ? `${s.avg_accuracy}% avg accuracy · ` : "") +
        `${s.quick_wins} quick wins / ${s.quick_losses} quick losses`;
    default:
      return "";
  }
}

// False when a skill's score is only a stand-in (50) because no games fed it.
function skillHasData(skill) {
  const s = skill.stats || {};
  switch (skill.key) {
    case "time_management": return !!s.games_analyzed;
    case "endgames": return !!s.games_reached_endgame;
    case "advantage_capitalization":
    case "resourcefulness": return !!s.qualifying_games;
    case "tactics":
      return s.blunders_per_game != null || s.avg_accuracy != null || !!(s.quick_wins || s.quick_losses);
    default: return true;
  }
}

function renderSkills(skills) {
  $("skills").innerHTML = skills.map((sk) => {
    const c = scoreColor(sk.score);
    const pct = Math.max(0, Math.min(100, Number(sk.score) || 0));
    return `<div class="skill" data-key="${esc(sk.key)}" style="--c:${c}">
      <div class="top">
        <span class="name">${esc(sk.label)}</span>
        <span class="conf ${esc(sk.confidence)}">${esc(sk.confidence)}</span>
      </div>
      <div class="top" style="margin-top:6px">
        <span class="score" style="color:${c}">${Math.round(sk.score)}</span>
        <span class="hintsm">details ›</span>
      </div>
      <div class="bar"><span style="width:${pct}%;background:${c};color:${c}"></span></div>
      <div class="detail">${esc(fmtStat(sk))}</div>
    </div>`;
  }).join("");
  document.querySelectorAll("#skills .skill").forEach((el) =>
    el.onclick = () => openDetail(el.dataset.key)
  );
}

function renderOpenings(op) {
  if (!op || !op.stats.top_families || !op.stats.top_families.length) {
    $("openings").innerHTML = `<p style="color:var(--muted)">No opening data.</p>`;
    return;
  }
  const best = op.stats.best_opening, worst = op.stats.worst_opening;
  const rows = op.stats.top_families.map((f) => {
    let badge = "";
    if (best && f.name === best.name) badge = `<span class="opbadge best">best</span>`;
    else if (worst && f.name === worst.name) badge = `<span class="opbadge worst">worst</span>`;
    const c = scoreColor(f.score_pct);
    return `<tr>
      <td>${esc(f.name)} ${badge}</td>
      <td>${esc(f.games)}</td>
      <td style="color:${c}">${esc(f.score_pct)}%</td>
      <td>${f.avg_accuracy != null ? esc(f.avg_accuracy) + "%" : "—"}</td>
    </tr>`;
  }).join("");
  $("openings").innerHTML = `<table class="optable">
    <thead><tr><th>Opening</th><th>Games</th><th>Score</th><th>Acc.</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
}

let TIPS = [];
function renderTips(tips) {
  TIPS = tips || [];
  if (!TIPS.length) { $("tips").innerHTML = `<p style="color:var(--muted)">No tips.</p>`; return; }
  $("tips").innerHTML = TIPS.map((t, i) => `
    <div class="tip clickabletip" data-i="${i}">
      <div class="tipdot ${esc(t.priority)}"></div>
      <div class="tipbody">
        <div class="ts">${esc(t.skill)} <span class="hintsm">— how to improve ›</span></div>
        <div class="tt">${esc(t.text)}</div>
      </div>
    </div>`).join("");
  document.querySelectorAll("#tips .clickabletip").forEach((el) =>
    el.onclick = () => openTip(+el.dataset.i));
}

// "This week's focus": one habit at a time, measured against the player's own
// starting rate (from /api/report's focus_habit; absent without engine data).
const FOCUS_STATUS = {
  new: ["Just started", "new"], improving: ["Improving", "improving"],
  steady: ["Holding steady", "steady"], worse: ["Needs attention", "worse"],
  graduated: ["Graduated", "graduated"],
};
function fmtRate(r) { return r === null || r === undefined ? "—" : (+r).toFixed(2).replace(/\.?0+$/, "") || "0"; }

function renderFocus(f) {
  const box = $("focusHabit");
  if (!f) { box.classList.add("hidden"); box.innerHTML = ""; return; }
  const [pill, cls] = FOCUS_STATUS[f.status] || [f.status, "steady"];
  const games = f.games_since_start;
  const current = f.current_per_game === null
    ? `<span class="fval muted">after ${Math.max(0, 3 - games)} more game${3 - games === 1 ? "" : "s"}</span>`
    : `<span class="fval">${esc(fmtRate(f.current_per_game))}</span>`;
  const wins = (f.recent_wins || []).map((w) => `<li>${esc(w)}</li>`).join("");
  box.innerHTML = `<div class="focuscard">
      <div class="fhead">
        <span class="feyebrow">This week's focus</span>
        <span class="fpill ${esc(cls)}">${esc(pill)}</span>
      </div>
      <div class="flabel">${esc(f.label)}</div>
      <div class="fplan">${esc(f.if_then)}</div>
      <div class="fstats">
        <div><span class="fval">${esc(fmtRate(f.baseline_per_game))}</span><span class="fcap">per game when you started</span></div>
        <div>${current}<span class="fcap">per game since${games ? ` (${esc(games)} game${games === 1 ? "" : "s"})` : ""}</span></div>
      </div>
      ${wins ? `<ul class="fwins">${wins}</ul>` : ""}
    </div>`;
  box.classList.remove("hidden");
}

/* ---- charts ---- */
// Hide a canvas, with a short note in its place (if it has room for one).
function hideChart(canvas, note = "") {
  canvas.style.display = "none";
  const el = $(canvas.id + "Note");
  if (!el) return;
  el.textContent = note;
  el.classList.toggle("hidden", !note);
}

// Chart.js is an outside script that may arrive after the first report, or never.
let chartState = "loading";          // then "ready" or "failed"
const WAITING_CHARTS = new Map();    // canvas -> stand-in for the chart to draw there

// Draw a chart, now or when Chart.js arrives, or say it's missing.
function makeChart(canvas, config) {
  if (chartState === "ready") {
    hideChart(canvas);              // clears an earlier note
    canvas.style.display = "";
    return new Chart(canvas, config);
  }
  if (chartState === "failed") {
    hideChart(canvas, "Chart unavailable: the chart library didn't load.");
    return null;
  }
  hideChart(canvas, "Loading chart…");
  const waiting = {
    config, chart: null,
    destroy() {
      if (waiting.chart) waiting.chart.destroy();
      else if (WAITING_CHARTS.get(canvas) === waiting) WAITING_CHARTS.delete(canvas);
    },
  };
  WAITING_CHARTS.set(canvas, waiting);
  return waiting;
}

function loadOutsideFiles() {
  const fonts = document.createElement("link");
  fonts.rel = "stylesheet";
  fonts.href = $("fonts").href;
  document.head.appendChild(fonts);

  const script = document.createElement("script");
  script.onload = script.onerror = () => {
    chartState = window.Chart ? "ready" : "failed";
    if (window.Chart) setChartDefaults();
    WAITING_CHARTS.forEach((w, canvas) => { w.chart = makeChart(canvas, w.config); });
    WAITING_CHARTS.clear();
  };
  script.src = "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js";
  document.head.appendChild(script);
}

function drawGauge(score) {
  const ctx = $("overallGauge");
  if (gaugeChart) gaugeChart.destroy();
  gaugeChart = makeChart(ctx, {
    type: "doughnut",
    data: {
      datasets: [{
        data: [score, 100 - score],
        backgroundColor: [scoreColor(score), COLORS.track],
        borderWidth: 0, cutout: "84%", borderRadius: [20, 0],
      }],
    },
    options: { animation: { duration: 700 }, rotation: -90, circumference: 360, plugins: { tooltip: { enabled: false }, legend: { display: false } } },
  });
}

function renderRadar(skills) {
  const ctx = $("radar");
  if (radarChart) radarChart.destroy();
  radarChart = makeChart(ctx, {
    type: "radar",
    data: {
      labels: skills.map((s) => s.label),
      datasets: [{
        data: skills.map((s) => s.score),
        backgroundColor: "rgba(69,208,138,.16)",
        borderColor: COLORS.accent, borderWidth: 2, borderJoinStyle: "round",
        pointBackgroundColor: skills.map((s) => scoreColor(s.score)),
        pointBorderColor: "#11141b", pointBorderWidth: 2, pointRadius: 5, pointHoverRadius: 7,
      }],
    },
    options: {
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        r: {
          min: 0, max: 100, ticks: { display: false, stepSize: 25 },
          grid: { color: "rgba(255,255,255,.08)", circular: true }, angleLines: { color: "rgba(255,255,255,.06)" },
          pointLabels: { color: "#c4cad6", font: { size: 12, weight: "500" }, padding: 10 },
        },
      },
    },
  });
}

function renderRating(series) {
  const ctx = $("rating");
  if (ratingChart) ratingChart.destroy();
  const box = ctx.parentElement;
  if (!series || series.length < 2) { box.style.display = "none"; return; }
  box.style.display = "";
  const h = box.clientHeight || 170;
  const grad = ctx.getContext("2d").createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, "rgba(110,168,255,.28)");
  grad.addColorStop(1, "rgba(110,168,255,0)");
  ratingChart = makeChart(ctx, {
    type: "line",
    data: {
      labels: series.map((_, i) => i),
      datasets: [{
        data: series.map((p) => p.r),
        borderColor: COLORS.accent2, borderWidth: 2, fill: true,
        backgroundColor: grad, pointRadius: 0, pointHoverRadius: 4, tension: .3,
        pointHoverBackgroundColor: COLORS.accent2,
      }],
    },
    options: {
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { display: false }, tooltip: { displayColors: false,
        callbacks: { title: () => "", label: (c) => `Rating ${c.parsed.y}` } } },
      scales: {
        x: { display: false },
        y: { grid: { color: COLORS.line }, border: { display: false }, ticks: { color: COLORS.muted, maxTicksLimit: 5 } },
      },
    },
  });
}

/* ===================== skill drill-down modal ===================== */
const STATUS_ICON = { good: "✅", bad: "🔥", warn: "⚠️", neutral: "•" };

function closeModal() {
  $("modal").classList.add("hidden");
  if (detailChart) { detailChart.destroy(); detailChart = null; }
}
$("modalClose").onclick = closeModal;
$("modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

function openDetail(key) {
  const d = DETAILS && DETAILS[key];
  if (!d) return;
  $("modal").classList.remove("tipmode");
  $("modalTitle").textContent = d.label || key;
  $("modalExtra").innerHTML = "";
  $("modalInterpH").textContent = "Interpretation";
  $("modalImproveH").textContent = "How to improve";
  if (detailChart) { detailChart.destroy(); detailChart = null; }
  const canvas = $("modalCanvas");

  hideChart(canvas);              // the panel's renderer shows it if there's data
  if (d.engine_required) {
    $("modalExtra").innerHTML = `<div class="engineprompt">🔬 This breakdown needs the
      <b>engine pass</b>. Tick <b>“Deep (Stockfish)”</b> at the top and re-run Analyze to
      see real per-move numbers here.</div>`;
  } else {
    (DETAIL_RENDER[key] || (() => {}))(d, canvas);
  }

  $("modalInterp").innerHTML = (d.interpretation || []).map((c) => `
    <div class="callout">
      <span class="ico">${STATUS_ICON[c.status] || "•"}</span>
      <div><div class="ctitle">${esc(c.title)}</div><div class="ctext">${esc(c.text)}</div></div>
    </div>`).join("");
  if (key === "openings") $("modalInterp").innerHTML += openingsRightSide(d);
  $("modalImprove").innerHTML = (d.how_to_improve || []).map((t) => `<li>${esc(t)}</li>`).join("");
  $("modal").classList.remove("hidden");
}

function openTip(i) {
  const t = TIPS[i];
  if (!t) return;
  $("modalTitle").textContent = `${t.skill} — how to improve`;
  if (detailChart) { detailChart.destroy(); detailChart = null; }
  hideChart($("modalCanvas"));
  $("modalExtra").innerHTML = `
    <div class="tiphead">
      <span class="tippri ${esc(t.priority)}">${esc(t.priority)} priority</span>
      <div class="tipsummary">${esc(t.text)}</div>
    </div>`;
  $("modalInterpH").textContent = "Why this is worth your attention";
  $("modalInterp").innerHTML = (t.rationale || []).map((r) => `
    <div class="callout"><span class="ico">•</span><div class="ctext">${esc(r)}</div></div>`).join("");
  $("modalImproveH").textContent = "Concrete steps to improve";
  $("modalImprove").innerHTML = (t.steps || []).map((s) => `<li>${esc(s)}</li>`).join("");
  $("modal").classList.add("tipmode");
  $("modal").classList.remove("hidden");
}

function mkChart(canvas, config) {
  detailChart = makeChart(canvas, config);
}

// Right-side content for the Openings panel: targeted per-opening tips + verdicts.
function openingsRightSide(d) {
  let html = "";
  const tips = d.specific_tips || [];
  if (tips.length) {
    html += `<h4 class="mt">🎯 Targeted advice — your most-played openings</h4>`;
    html += tips.map((t) => `
      <div class="callout">
        <span class="ico">${t.color === "White" ? "♙" : "♟"}</span>
        <div>
          <div class="ctitle">${esc(t.color)}: ${esc(t.name)} <span style="color:var(--muted);font-weight:400">· ${esc(t.games)} games · ${esc(t.score_pct)}% score</span></div>
          <div class="ctext">${esc(t.text)}</div>
        </div>
      </div>`).join("");
  }
  const pop = d.popular_openings || [];
  if (pop.length) {
    html += `<h4 class="mt">Your popular openings</h4>`;
    html += pop.map((o) => `
      <div class="callout">
        <span class="ico">${STATUS_ICON[o.status] || "•"}</span>
        <div><div class="ctitle">${esc(o.name)}</div><div class="ctext">${esc(o.text)}</div></div>
      </div>`).join("");
  }
  return html;
}
const AX = (extra = {}) => Object.assign({
  grid: { color: COLORS.line }, border: { display: false }, ticks: { color: COLORS.muted },
}, extra);

const DETAIL_RENDER = {
  win_rate(d, canvas) {
    const D = d.data;
    const cats = ["white", "black", "both"];
    mkChart(canvas, {
      type: "bar",
      data: {
        labels: ["White", "Black", "Both"],
        datasets: [
          { label: "Win", data: cats.map((c) => D[c].win), backgroundColor: COLORS.good, stack: "s" },
          { label: "Draw", data: cats.map((c) => D[c].draw), backgroundColor: "#9aa3b0", stack: "s" },
          { label: "Lose", data: cats.map((c) => D[c].lose), backgroundColor: COLORS.bad, stack: "s" },
        ],
      },
      options: {
        plugins: { legend: { labels: { color: COLORS.muted } } },
        scales: { x: AX(), y: AX({ max: 100, title: { display: true, text: "%", color: COLORS.muted } }) },
      },
    });
  },

  openings(d, canvas) {
    const m = d.move15;
    // No evaluated game reached move 15: nothing to draw, only the lists below.
    if (m.both != null) mkChart(canvas, {
      type: "bar",
      data: {
        labels: ["Both", "White", "Black"],
        datasets: [{
          label: "Avg score after move 15 (pawns)",
          data: [m.both, m.white, m.black],
          backgroundColor: ["Both", "White", "Black"].map((_, i) =>
            [m.both, m.white, m.black][i] >= 0 ? COLORS.good : COLORS.bad),
        }],
      },
      options: {
        plugins: { legend: { display: false }, title: { display: true, text: "Score on move 15", color: COLORS.muted } },
        scales: { x: AX(), y: AX() },
      },
    });
    // Per-opening win/draw/loss bars, grouped by title and split White / Black.
    const oprow = (o) => `
      <div class="minirow">
        <div style="flex:1; min-width:0; padding-right:8px">
          <div class="mtitle" style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis">${esc(o.name)}</div>
        </div>
        <span style="width:118px; flex:none; display:flex; height:15px; border-radius:5px; overflow:hidden; background:var(--panel2)">
          <span style="width:${Number(o.win) || 0}%;background:${COLORS.good}"></span>
          <span style="width:${Number(o.draw) || 0}%;background:#9aa3b0"></span>
          <span style="width:${Number(o.lose) || 0}%;background:${COLORS.bad}"></span>
        </span>
        <span class="mtext" style="width:34px; flex:none; text-align:right">${esc(o.games)}g</span>
      </div>`;
    const section = (title, rows) => rows && rows.length
      ? `<h4 class="mt">${title}</h4><div class="minilist">${rows.map(oprow).join("")}</div>`
      : "";
    $("modalExtra").innerHTML =
      section("♙ White openings (win / draw / loss)", d.white_openings) +
      section("♟ Black openings (win / draw / loss)", d.black_openings);
  },

  advantage_capitalization(d, canvas) {
    bucketChart(canvas, d.buckets, "won", "% of advantages converted to wins", COLORS.good,
      (b) => `+${b.threshold}`);
  },
  resourcefulness(d, canvas) {
    bucketChart(canvas, d.buckets, "saved", "% of bad positions saved (win/draw)", COLORS.accent2,
      (b) => `${b.threshold}`);
  },

  tactics(d, canvas) {
    const keys = ["blunders", "mistakes", "inaccuracies"];
    mkChart(canvas, {
      type: "bar",
      data: {
        labels: ["Blunders", "Mistakes", "Inaccuracies"],
        datasets: [
          { label: "You", data: keys.map((k) => d.user[k]), backgroundColor: COLORS.accent },
          { label: "Opponents", data: keys.map((k) => d.opponent[k]), backgroundColor: "#c98b5a" },
        ],
      },
      options: {
        plugins: { legend: { labels: { color: COLORS.muted } }, title: { display: true, text: "Per game", color: COLORS.muted } },
        scales: { x: AX(), y: AX() },
      },
    });
    const st = d.per_stage || {};
    const row = (name) => st[name]
      ? `<div class="minirow"><span class="mtitle" style="width:110px;text-transform:capitalize">${esc(name)}</span>
         <span class="mtext">${esc(st[name].blunders)} blunders · ${esc(st[name].mistakes)} mistakes · ${esc(st[name].inaccuracies)} inaccuracies</span></div>`
      : "";
    $("modalExtra").innerHTML = `<h4 class="mt">Where your errors happen</h4>
      <div class="minilist">${row("opening")}${row("middlegame")}${row("endgame")}</div>
      <div class="mtext" style="margin-top:8px">Average centipawn loss: <b>${esc(d.user.avg_cpl)}</b> (you) vs <b>${esc(d.opponent.avg_cpl)}</b> (opponents).</div>`;
  },

  time_management(d, canvas) {
    const p = d.phases || {};
    if (!p.opening && !p.middlegame && !p.endgame) {
      hideChart(canvas, "No clock data to chart.");
      return;
    }
    mkChart(canvas, {
      type: "bar",
      data: {
        labels: ["Opening", "Middlegame", "Endgame"],
        datasets: [{ label: "Avg seconds per move", data: [p.opening, p.middlegame, p.endgame],
          backgroundColor: COLORS.accent2 }],
      },
      options: {
        plugins: { legend: { display: false }, title: { display: true, text: "Time spent per phase", color: COLORS.muted } },
        scales: { x: AX(), y: AX() },
      },
    });
  },

  endgames(d, canvas) {
    const s = d.summary || {}; const c = s.cats || {};
    mkChart(canvas, {
      type: "bar",
      data: {
        labels: [`Convert winning\n(${(c.winning||{}).games||0})`, `Hold equal\n(${(c.equal||{}).games||0})`, `Save losing\n(${(c.losing||{}).games||0})`],
        datasets: [{
          label: "Success %",
          data: [s.winning_conversion, s.equal_hold, s.losing_save],
          backgroundColor: [COLORS.good, COLORS.accent2, COLORS.warn],
        }],
      },
      options: {
        plugins: { legend: { display: false }, title: { display: true, text: `Endgame outcomes (${s.reached} reached)`, color: COLORS.muted } },
        scales: { x: AX(), y: AX({ max: 100 }) },
      },
    });
    const notable = (d.notable || []).map((nrow) => {
      const ico = nrow.type === "saved" ? "💪" : "🔥";
      const verb = nrow.type === "saved"
        ? `Saved a lost endgame (entered ${nrow.entry}) → ${nrow.result}`
        : `Threw a winning endgame (entered +${nrow.entry}) → ${nrow.result}`;
      const href = /^https?:\/\//i.test(nrow.url || "") ? nrow.url : "";
      const link = href
        ? `<a href="${esc(href)}" target="_blank" rel="noopener" style="color:var(--accent2)">${esc(verb)}</a>`
        : esc(verb);
      return `<div class="minirow"><span class="ico">${ico}</span>
        <div><div class="mtitle">${esc(nrow.opening || "Game")}</div>
        <div class="mtext">${link}</div></div></div>`;
    }).join("");
    if (notable) $("modalExtra").innerHTML = `<h4 class="mt">Notable endgames</h4><div class="minilist">${notable}</div>`;
  },
};

function bucketChart(canvas, buckets, field, title, color, labeler) {
  mkChart(canvas, {
    type: "bar",
    data: {
      labels: buckets.map((b) => `${labeler(b)} (${b.games})`),
      datasets: [{ label: title, data: buckets.map((b) => b.pct), backgroundColor: color }],
    },
    options: {
      plugins: { legend: { display: false }, title: { display: true, text: title, color: COLORS.muted } },
      scales: { x: AX({ title: { display: true, text: "advantage threshold (pawns) · n games", color: COLORS.muted } }),
                y: AX({ max: 100 }) },
    },
  });
}

/* ===================== recent games + warming status ===================== */
function timeAgo(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 3600) return Math.round(s / 60) + "m ago";
  if (s < 86400) return Math.round(s / 3600) + "h ago";
  return Math.round(s / 86400) + "d ago";
}

const GAMES_PAGE = 10;
function renderGames(games) {
  const gameRow = (g) => `
    <div class="gamerow">
      <span class="res ${esc(g.result)}">${g.result === "win" ? "W" : g.result === "draw" ? "½" : "L"}</span>
      <span class="opn"><span class="colordot ${esc(g.color)}"></span>${esc(g.opening_name)}</span>
      <span class="meta2">${esc(g.time_class)} · ${esc(g.user_rating || "?")} vs ${esc(g.opp_rating || "?")} · ${esc(timeAgo(g.end_time))}</span>
      <button data-uuid="${esc(g.uuid)}">Review ›</button>
    </div>`;

  const list = $("gameslist");
  if (!games.length) {
    list.innerHTML = `<p style="color:var(--muted)">No games.</p>`;
    return;
  }

  let shown = GAMES_PAGE;
  const draw = () => {
    const rows = games.slice(0, shown).map(gameRow).join("");
    const more = shown < games.length
      ? `<button id="showmore" class="showmore">Show more (${games.length - shown})</button>`
      : "";
    list.innerHTML = rows + more;
    list.querySelectorAll(".gamerow button").forEach((b) =>
      b.onclick = () => openReview(b.dataset.uuid));
    const moreBtn = $("showmore");
    if (moreBtn) moreBtn.onclick = () => { shown = games.length; draw(); };
  };
  draw();
}

// Background (pre-warming) progress. Asks only while a run is queued or running.
const STATUS_POLL_MS = 4000;
const STATUS_IDLE_LIMIT = 3;     // "nothing running" answers in a row before stopping: a run
                                 // may not have started yet when the report appears
const STATUS_ERROR_LIMIT = 15;   // failed checks in a row (about a minute)
let statusTimer = null;
let STATUS_RUN = 0;              // bumped to drop replies meant for an earlier report

function stopStatusPolling() {
  STATUS_RUN++;
  if (statusTimer) { clearTimeout(statusTimer); statusTimer = null; }
  $("warmbadge").classList.add("hidden");
}

// What a status reply means: "ready", "active" (queued or running), "idle" or
// "unavailable" (no engine). Servers without `state` only say `warming`.
function statusPhase(s) {
  if (s.state === "unavailable" || (!s.state && !s.available)) return "unavailable";
  if (s.state === "ready" || (s.total > 0 && s.cached >= s.total)) return "ready";
  if (s.state ? s.state === "queued" || s.state === "running" : s.warming) return "active";
  return "idle";
}

function startStatusPolling() {
  stopStatusPolling();
  const run = STATUS_RUN, username = CURRENT_USER;
  let idle = 0, errors = 0;
  const poll = async () => {
    statusTimer = null;
    let phase = null;
    try {
      const r = await fetch("/api/engine-status?username=" + encodeURIComponent(username));
      const s = await r.json();
      if (run !== STATUS_RUN) return;
      if (r.ok) { phase = statusPhase(s); showWarmProgress(s, phase); }
    } catch (e) {
      if (run !== STATUS_RUN) return;   // network blip: keep trying for a while
    }
    if (phase === "ready" || phase === "unavailable") return;
    errors = phase === null ? errors + 1 : 0;
    if (phase === "idle") idle++;
    else if (phase === "active") idle = 0;
    if (idle >= STATUS_IDLE_LIMIT || errors >= STATUS_ERROR_LIMIT) {
      $("warmbadge").classList.add("hidden");
      return;
    }
    statusTimer = setTimeout(poll, STATUS_POLL_MS);
  };
  poll();
}

function showWarmProgress(s, phase) {
  const badge = $("warmbadge");
  // No progress to show for a queued run, or if the server has dropped the games.
  // A Deep report already has what "ready" offers.
  const visible = (phase === "ready" && !LAST_REPORT.engine_used)
    || (phase === "active" && s.state !== "queued" && s.total > 0);
  badge.classList.toggle("hidden", !visible);
  if (!visible) return;
  badge.innerHTML = phase === "ready"
    ? `✅ Deep engine analysis ready for all <b>${esc(s.total)}</b> recent games — tick “Deep (Stockfish)” and re-run for full engine metrics.`
    : `⚙ Analyzing games in the background… <b>${esc(s.cached)}/${esc(s.total)}</b> ready`;
}

/* ===================== shared board ===================== */
// Every board (review, drills, mistake deck, sandbox) is drawn by drawBoard():
// SVG pieces (CSS data URIs, no extra requests), rank/file labels, last-move,
// selection, legal-move and check highlights, and pointer dragging. The board
// size is one setting shared by all boards and remembered in localStorage.

// FEN letter -> piece class, e.g. "N" -> "wN", "q" -> "bQ".
const pieceClass = (ch) => (ch === ch.toUpperCase() ? "w" : "b") + ch.toUpperCase();

const BOARD_SIZE_KEY = "chessstats.boardSize";
const BOARD_MIN = 280, BOARD_MAX = 760, BOARD_STEP = 40, BOARD_DEFAULT = 440;
// Extra flip the player asked for, per board, on top of its default orientation.
const BOARD_FLIP = { board: false, pboard: false, dboard: false, sboard: false };
const BOARD_REDRAW = {};   // board id -> function that redraws it (for the flip button)

function boardSize() {
  try {
    const v = parseInt(localStorage.getItem(BOARD_SIZE_KEY), 10);
    if (v >= BOARD_MIN && v <= BOARD_MAX) return v;
  } catch (_) { /* storage blocked: fall back to the default */ }
  return BOARD_DEFAULT;
}

function setBoardSize(px) {
  px = Math.max(BOARD_MIN, Math.min(BOARD_MAX, Math.round(px)));
  document.documentElement.style.setProperty("--board-size", px + "px");
  try { localStorage.setItem(BOARD_SIZE_KEY, String(px)); } catch (_) { /* fine */ }
  const fill = ((px - BOARD_MIN) / (BOARD_MAX - BOARD_MIN) * 100).toFixed(1) + "%";
  document.querySelectorAll(".boardtools input[type=range]").forEach((r) => {
    r.value = px;
    r.style.setProperty("--fill", fill);   // filled part of the track (Chrome/Safari)
  });
}

// Toolbar under each board: flip, and a size slider with − / + buttons.
function initBoardTools() {
  document.querySelectorAll(".boardtools").forEach((bar) => {
    const id = bar.dataset.board;
    bar.innerHTML = `
      <button class="bt-flip" title="Flip board">⇅ <span>Flip</span></button>
      <div class="bsize" title="Board size">
        <button class="bt-small" aria-label="Smaller board">−</button>
        <input type="range" min="${BOARD_MIN}" max="${BOARD_MAX}" step="10" aria-label="Board size">
        <button class="bt-big" aria-label="Bigger board">+</button>
      </div>`;
    bar.querySelector(".bt-flip").onclick = () => {
      BOARD_FLIP[id] = !BOARD_FLIP[id];
      if (BOARD_REDRAW[id]) BOARD_REDRAW[id]();
    };
    const range = bar.querySelector("input");
    range.oninput = () => setBoardSize(+range.value);
    bar.querySelector(".bt-small").onclick = () => setBoardSize(boardSize() - BOARD_STEP);
    bar.querySelector(".bt-big").onclick = () => setBoardSize(boardSize() + BOARD_STEP);
  });
  setBoardSize(boardSize());
}

// Draw `map` ({square: FEN letter}) into `el`.
// o: flip, sel (square), last ({from,to}), onSquare(sq), onDrop(from,to),
//    canDrag(sq), fen (asks the server for legal-move hints and the check marker),
//    check (square of the king in check, when already known).
function drawBoard(el, map, o = {}) {
  const flip = !!o.flip;
  const last = o.last || {};
  let html = "";
  for (let dr = 0; dr < 8; dr++) {
    for (let dc = 0; dc < 8; dc++) {
      const file = flip ? 7 - dc : dc;
      const rank = flip ? dr + 1 : 8 - dr;
      const name = "abcdefgh"[file] + rank;
      const ch = map[name];
      const dark = (file + rank) % 2 === 1;   // a1 is dark
      let cls = `sq ${dark ? "dark" : "light"}`;
      if (name === last.from || name === last.to) cls += " lm";
      if (name === o.sel) cls += " psel";
      if (name === o.check) cls += " chk";
      if (ch) cls += " occ";
      let inner = "";
      if (dc === 0) inner += `<span class="co rk">${rank}</span>`;
      if (dr === 7) inner += `<span class="co fl">${"abcdefgh"[file]}</span>`;
      if (ch) inner += `<span class="pc ${esc(pieceClass(ch))}"></span>`;
      html += `<div class="${cls}" data-sq="${name}">${inner}</div>`;
    }
  }
  el.innerHTML = html;
  el.classList.toggle("interactive", !!o.onSquare);
  el._board = { onSquare: o.onSquare, onDrop: o.onDrop, canDrag: o.canDrag, sel: o.sel,
    fen: o.fen || null };
  if (!el._wired) wireBoard(el);
  if (o.fen) {
    legalFor(o.fen).then((info) => {
      if (!info || el._board.fen !== o.fen) return;
      if (info.check) {
        const k = el.querySelector(`.sq[data-sq="${info.check}"]`);
        if (k) k.classList.add("chk");
      }
      if (o.sel && o.onSquare) markTargets(el, info, o.sel);
    });
  }
}

// ---- legal moves (server-side python-chess; cached per position) ----
const LEGAL_CACHE = new Map();
function legalFor(fen) {
  if (!fen) return Promise.resolve(null);
  if (!LEGAL_CACHE.has(fen)) {
    if (LEGAL_CACHE.size > 200) LEGAL_CACHE.clear();
    const p = fetch("/api/board/legal?fen=" + encodeURIComponent(fen))
      .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then((d) => { p.value = d; return d; })
      .catch(() => {     // forget it, so the next draw asks again
        if (LEGAL_CACHE.get(fen) === p) LEGAL_CACHE.delete(fen);
        return null;
      });
    LEGAL_CACHE.set(fen, p);
  }
  return LEGAL_CACHE.get(fen);
}
// The cached answer, if it has arrived: {moves, check} or undefined.
const legalNow = (fen) => { const p = fen && LEGAL_CACHE.get(fen); return p && p.value; };

// False only when the move is known to be illegal (unknown positions pass, and
// the server still checks every move).
function moveAllowed(fen, uci) {
  const info = legalNow(fen);
  return !info || !info.moves.length || info.moves.includes(uci.slice(0, 4));
}

function markTargets(el, info, from) {
  el.querySelectorAll(".sq.tgt").forEach((s) => s.classList.remove("tgt"));
  for (const m of info.moves) {
    if (m.slice(0, 2) !== from) continue;
    const s = el.querySelector(`.sq[data-sq="${m.slice(2, 4)}"]`);
    if (s) s.classList.add("tgt");
  }
}

// Clicks and pointer drags. A drag that ends on another square calls onDrop,
// or by default plays it as two clicks (pick up, then put down).
function wireBoard(el) {
  el._wired = true;
  let drag = null, suppressClick = false;
  el.addEventListener("click", (e) => {
    if (suppressClick) { suppressClick = false; return; }
    const sq = e.target.closest(".sq");
    if (sq && el._board.onSquare) el._board.onSquare(sq.dataset.sq);
  });
  el.addEventListener("pointerdown", (e) => {
    const b = el._board;
    const pc = e.target.closest(".pc");
    if (!pc || !b.onSquare || e.button !== 0) return;
    const from = pc.parentElement.dataset.sq;
    if (b.canDrag && !b.canDrag(from)) return;
    e.preventDefault();   // no text selection or native image drag
    drag = { from, pc, x: e.clientX, y: e.clientY, ghost: null, id: e.pointerId };
  });
  window.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    if (!drag.ghost) {
      if (Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 5) return;
      const r = drag.pc.getBoundingClientRect();
      const g = drag.pc.cloneNode();
      g.classList.add("ghost");
      g.style.width = r.width + "px"; g.style.height = r.height + "px";
      document.body.appendChild(g);
      drag.ghost = g; drag.w = r.width;
      drag.pc.classList.add("lifted");
      const info = legalNow(el._board.fen);   // show where it can go while in the air
      if (info) markTargets(el, info, drag.from);
    }
    drag.ghost.style.transform =
      `translate(${e.clientX - drag.w / 2}px, ${e.clientY - drag.w / 2}px)`;
    el.querySelectorAll(".sq.hover").forEach((s) => s.classList.remove("hover"));
    const sq = squareAt(el, e);
    if (sq) sq.classList.add("hover");
  });
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const d = drag; drag = null;
    if (!d.ghost) return;               // a plain click: the click handler takes it
    d.ghost.remove();
    suppressClick = true;
    setTimeout(() => { suppressClick = false; }, 0);
    if (!d.pc.isConnected) return;      // the board was redrawn mid-drag: not a move any more
    const sq = e.type === "pointerup" ? squareAt(el, e) : null;
    const to = sq ? sq.dataset.sq : null;
    const b = el._board;
    if (!to || to === d.from) {          // dropped off the board or back home
      d.pc.classList.remove("lifted");
      el.querySelectorAll(".sq.hover, .sq.tgt").forEach((s) => s.classList.remove("hover", "tgt"));
      if (b.sel && b.fen) { const info = legalNow(b.fen); if (info) markTargets(el, info, b.sel); }
      return;
    }
    if (b.onDrop) b.onDrop(d.from, to);
    else {
      if (b.sel !== d.from) b.onSquare(d.from);
      el._board.onSquare(to);
    }
    // Still on the old drawing (the move was refused, or awaits the server)?
    if (d.pc.isConnected) {
      d.pc.classList.remove("lifted");
      el.querySelectorAll(".sq.hover").forEach((s) => s.classList.remove("hover"));
    }
  };
  window.addEventListener("pointerup", end);
  window.addEventListener("pointercancel", end);
}

function squareAt(el, e) {
  const over = document.elementFromPoint(e.clientX, e.clientY);
  const sq = over && over.closest ? over.closest(".sq") : null;
  return sq && el.contains(sq) ? sq : null;
}

// UCI for from->to, auto-queening a pawn that reaches the last rank.
function withPromotion(map, from, to) {
  const p = map[from];
  return from + to + (p && p.toLowerCase() === "p" && (to[1] === "8" || to[1] === "1") ? "q" : "");
}

/* ===================== game review overlay ===================== */
let REVIEW = null;   // {moves, ...}
let REVIEW_PLY = 0;  // 0 == initial position
let REVIEW_RUN = 0;  // bumped to drop a reply for a review that was closed or replaced

function closeReview() { $("review").classList.add("hidden"); REVIEW = null; REVIEW_RUN++; }
$("reviewClose").onclick = closeReview;

async function openReview(uuid) {
  const run = ++REVIEW_RUN;
  $("review").classList.remove("hidden");
  $("reviewtitle").textContent = "Analyzing game with Stockfish…";
  $("movelist").innerHTML = `<div class="loading" style="padding:30px"><div class="spinner"></div><span class="loadmsg">Reviewing every move…</span></div>`;
  $("moveinfo").innerHTML = ""; $("summarybar").innerHTML = ""; $("board").innerHTML = "";
  $("keymoments").innerHTML = ""; RETRY = null;
  const cancelNotice = slowNotice((t) => {
    const el = $("movelist").querySelector(".loadmsg");
    if (el && run === REVIEW_RUN) el.textContent = t;
  }, [
    [20, "Still reviewing. Stockfish takes longer on long games, or while it's analyzing "
       + "your other games in the background."],
    [60, "Still working. If this game isn't cached yet, the app may also be waiting on chess.com."],
  ]);
  try {
    const report = LAST_REPORT, user = CURRENT_USER;
    if (report && report.focusReady) await report.focusReady;
    if (run !== REVIEW_RUN) return;
    const focus = (report && report.focus_habit && report.focus_habit.key) || "";
    const classes = ((report && report.meta && report.meta.time_class_filter) || []).join(",");
    const r = await fetch(`/api/review?username=${encodeURIComponent(user)}&uuid=${encodeURIComponent(uuid)}`
      + (classes ? `&time_class=${encodeURIComponent(classes)}` : "")
      + (focus ? `&focus=${encodeURIComponent(focus)}` : ""));
    const d = await r.json();
    if (run !== REVIEW_RUN) return;
    if (!r.ok) throw new Error(d.detail || "Review failed");
    REVIEW = d; REVIEW_PLY = 0;
    const mine = (d.moves || []).find((m) => m.is_user);
    REVIEW_BLACK = mine ? mine.side === "b"
      : ((d.black && d.black.username) || "").toLowerCase() === (CURRENT_USER || "").toLowerCase();
    const w = (d.white && d.white.username) || "White", b = (d.black && d.black.username) || "Black";
    $("reviewtitle").innerHTML = `${esc(w)} vs ${esc(b)} · <span style="color:var(--muted)">${esc(d.opening_name)} · depth ${esc(d.depth)} · your ACPL ${esc(d.acpl)}</span>`;
    renderSummary(d.summary);
    renderMoveList(d.moves);
    renderKeyMoments(d.key_moments);
    // Lead with the key moments when there are any; otherwise start at move 1.
    if (d.key_moments && d.key_moments.length) showMoment(0);
    else gotoPly(0);
  } catch (e) {
    if (run !== REVIEW_RUN) return;
    $("reviewtitle").textContent = "Review failed";
    $("movelist").innerHTML = `<div class="errorbox">⚠ ${esc(networkMessage(e))}</div>`;
  } finally {
    cancelNotice();
  }
}

function renderSummary(sum) {
  const order = ["Brilliant", "Best", "Excellent", "Good", "Book", "Inaccuracy", "Mistake", "Miss", "Blunder"];
  $("summarybar").innerHTML = order.filter((k) => sum[k]).map((k) =>
    `<span class="chip cls-${k}">${esc(sum[k])} ${k}</span>`).join("");
}

function renderMoveList(moves) {
  let html = "", i = 0;
  while (i < moves.length) {
    const wm = moves[i], bm = moves[i + 1];
    const cell = (m) => m
      ? `<div class="mv" data-ply="${esc(m.ply)}"><span class="ic cls-${esc(m.cls)}"></span>${esc(m.san)}</div>`
      : `<div></div>`;
    html += `<div class="mvpair"><span class="mvno">${esc(wm.move_no)}.</span>${cell(wm)}${cell(bm)}</div>`;
    i += 2;
  }
  $("movelist").innerHTML = html;
  document.querySelectorAll("#movelist .mv").forEach((el) =>
    el.onclick = () => gotoPly(+el.dataset.ply));
}

// The review board puts the player's own colour at the bottom; the Flip
// button turns it around. The eval bar follows the orientation.
let REVIEW_BLACK = false;
const reviewFlip = () => REVIEW_BLACK !== BOARD_FLIP.board;
let REVIEW_VIEW = null;   // what the review board shows now: {fen, hl, arrows}

// The square of the king in check, if `san` (the move that led to `fen`) gave check.
function checkedKing(fen, san) {
  if (!/[+#]$/.test(san || "")) return null;
  const king = fen.split(" ")[1] === "w" ? "K" : "k", map = fenPieces(fen);
  return Object.keys(map).find((sq) => map[sq] === king);
}

// hl: the move that led to `fen`, {from, to, san}. Only a board that can be
// played on needs the legal moves, so stepping through a review asks for nothing.
function fenToBoard(fen, hl) {
  REVIEW_VIEW = { fen, hl, arrows: [] };
  const retry = RETRY && !RETRY.done;
  drawBoard($("board"), fenPieces(fen), {
    flip: reviewFlip(), last: hl,
    fen: retry ? fen : null,
    check: hl && checkedKing(fen, hl.san),
    sel: retry ? RETRY.sel : null,
    onSquare: retry ? retrySquareClick : null,
    canDrag: retry ? retryOwn : null,
  });
  $("evalbar").classList.toggle("flipped", reviewFlip());
}

function redrawReview() {
  if (!REVIEW_VIEW) return;
  const { fen, hl, arrows } = REVIEW_VIEW;
  fenToBoard(fen, hl);
  drawArrows(arrows);
}
BOARD_REDRAW.board = redrawReview;

// Center of a square (e.g. "e4") in board units (8x8), honoring board flip.
function squareCenterXY(name, flip) {
  const f = "abcdefgh".indexOf(name[0]), rank = +name[1];
  return { x: (flip ? 7 - f : f) + 0.5, y: (flip ? rank - 1 : 8 - rank) + 0.5 };
}

// Overlay arrows on a board element. arrows: [{from,to,color}]; flip for black POV.
function drawArrowsOn(boardEl, arrows, flip) {
  const prev = boardEl.querySelector("svg.arrows");
  if (prev) prev.remove();
  if (!arrows || !arrows.length) return;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "arrows");
  svg.setAttribute("viewBox", "0 0 8 8");
  svg.setAttribute("preserveAspectRatio", "none");
  for (const a of arrows) {
    const p0 = squareCenterXY(a.from, flip), p1 = squareCenterXY(a.to, flip);
    const dx = p1.x - p0.x, dy = p1.y - p0.y;
    const len = Math.hypot(dx, dy) || 1;
    const ux = dx / len, uy = dy / len;     // unit direction
    const px = -uy, py = ux;                  // perpendicular
    const head = 0.34, halfW = 0.19;          // arrowhead size
    const sx = p0.x + ux * 0.30, sy = p0.y + uy * 0.30;   // start (just off origin square)
    const tipX = p1.x - ux * 0.12, tipY = p1.y - uy * 0.12;
    const baseX = tipX - ux * head, baseY = tipY - uy * head;
    const line = document.createElementNS(NS, "line");
    line.setAttribute("x1", sx); line.setAttribute("y1", sy);
    line.setAttribute("x2", baseX); line.setAttribute("y2", baseY);
    line.setAttribute("stroke", a.color); line.setAttribute("stroke-width", "0.15");
    line.setAttribute("stroke-linecap", "round");
    const headEl = document.createElementNS(NS, "polygon");
    headEl.setAttribute("points",
      `${tipX},${tipY} ${baseX + px * halfW},${baseY + py * halfW} ${baseX - px * halfW},${baseY - py * halfW}`);
    headEl.setAttribute("fill", a.color);
    svg.appendChild(line); svg.appendChild(headEl);
  }
  boardEl.appendChild(svg);
}

const drawArrows = (arrows) => {
  if (REVIEW_VIEW) REVIEW_VIEW.arrows = arrows;
  drawArrowsOn($("board"), arrows, reviewFlip());
};

function gotoPly(ply) {
  if (!REVIEW) return;
  RETRY = null;
  document.querySelectorAll("#keymoments .km").forEach((el) => el.classList.remove("on"));
  REVIEW_PLY = Math.max(0, Math.min(REVIEW.moves.length, ply));
  const moves = REVIEW.moves;
  let fen, evalCp, m = null;
  if (REVIEW_PLY === 0) {
    fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
    evalCp = REVIEW.initial_eval;
  } else {
    m = moves[REVIEW_PLY - 1];
    fen = m.fen; evalCp = m.eval;
  }
  fenToBoard(fen, prevMoveHl(REVIEW_PLY));
  // Suggestion arrow: the engine's best move, when it differs from what was played.
  const arrows = [];
  if (m && m.best_uci && m.best_uci !== m.uci) {
    arrows.push({ from: m.best_uci.slice(0, 2), to: m.best_uci.slice(2, 4), color: "#7cc66e" });
  }
  drawArrows(arrows);
  // eval bar: white advantage; clamp display to +-600cp
  const frac = Math.max(0, Math.min(1, 0.5 + (Math.max(-600, Math.min(600, evalCp)) / 1200)));
  $("evalfill").style.height = (frac * 100) + "%";
  $("navLabel").textContent = REVIEW_PLY === 0 ? "Start"
    : `${m.move_no}${m.side === "w" ? "." : "…"} ${m.san}`;
  document.querySelectorAll("#movelist .mv").forEach((el) =>
    el.classList.toggle("sel", +el.dataset.ply === REVIEW_PLY));
  const selEl = document.querySelector(`#movelist .mv[data-ply="${REVIEW_PLY}"]`);
  if (selEl) selEl.scrollIntoView({ block: "nearest" });
  renderMoveInfo(m);
}

// Three-line coaching for a costly move (what happened / what you missed /
// next time ask), built from the server's verified facts.
function coachHtml(c) {
  if (!c) return "";
  const row = (label, text, cls) => text
    ? `<div class="cline ${esc(cls)}"><span class="clabel">${esc(label)}</span><span>${esc(text)}</span></div>` : "";
  const cause = c.cause_label
    ? `<span class="ccause ${c.kind === "process" ? "process" : "content"}">${esc(c.cause_label)}</span>` : "";
  const also = (c.also || []).map((a) => `<span class="ccause also">${esc(a)}</span>`).join("");
  return `<div class="coach">
      <div class="chead">${cause}${also}<span class="cswing">${esc(c.swing || "")}</span></div>
      ${row("What happened", c.what || c.headline, "what")}
      ${row("Why it hurts", c.why, "why")}
      ${row("What you missed", c.missed, "missed")}
      ${row("Why it's better", c.better, "better")}
      ${row("Next time, ask", c.ask, "ask")}
      ${c.evals ? `<div class="cevals">${esc(c.evals)}</div>` : ""}
    </div>`;
}

// Why a good move works: the tactic or idea it plays and the engine's line.
function praiseHtml(p) {
  if (!p) return "";
  const row = (label, text, cls) => text
    ? `<div class="cline ${esc(cls)}"><span class="clabel">${esc(label)}</span><span>${esc(text)}</span></div>` : "";
  const chips = (p.labels || []).map((l) => `<span class="ccause good">${esc(l)}</span>`).join("");
  return `<div class="coach praise">
      <div class="chead">${chips}<span class="cswing">${esc(p.headline)}</span></div>
      ${row("Why it works", p.why, "what")}
      ${row("What follows", p.line, "line")}
      ${row("Also good", p.alt, "missed")}
      ${p.evals ? `<div class="cevals">${esc(p.evals)}</div>` : ""}
    </div>`;
}

function renderMoveInfo(m) {
  if (!m) { $("moveinfo").innerHTML = `<div class="mibody">Starting position. Use ← / → to step through the game.</div>`; return; }
  const evalP = (m.eval / 100).toFixed(1);
  const who = m.is_user ? "You" : "Opponent";
  const hasLine = m.best_line && m.best_line.length;
  const chips = hasLine
    ? m.best_line.map((san, i) => `<span class="lnmv" data-i="${i}">${esc(san)}</span>`).join(" ")
    : "";
  const lineBlock = hasLine
    ? `<button id="lineBtn" class="linebtn">Show engine line ▸</button>
       <div id="engineLine" class="line hidden">Engine line — click a move to play it on the board: ${chips}</div>`
    : "";
  const body = m.coach
    ? coachHtml(m.coach)
    : m.praise
    ? praiseHtml(m.praise)
    : m.explanation
    ? esc(m.explanation)
    : `${who} played <b>${esc(m.san)}</b>. Engine's choice: ${esc(m.best_san || "—")}. Evaluation: ${evalP >= 0 ? "+" : ""}${evalP} (White).`;
  $("moveinfo").innerHTML = `
    <div class="mihead"><span class="tag cls-${esc(m.cls)}">${esc(m.cls)}</span>
      <b>${esc(m.move_no)}${m.side === "w" ? "." : "…"} ${esc(m.san)}</b>
      <span style="color:var(--muted);font-size:12px">${who}${m.cpl && !(REVIEW && REVIEW.beginner) ? " · −" + (m.cpl/100).toFixed(1) + " pawns" : ""}</span>
    </div>
    <div class="mibody">${body}</div>${lineBlock}`;
  const lineBtn = $("lineBtn");
  if (lineBtn) lineBtn.onclick = () => {
    const hidden = $("engineLine").classList.toggle("hidden");
    lineBtn.textContent = hidden ? "Show engine line ▸" : "Hide engine line ▾";
    if (hidden) gotoPly(REVIEW_PLY);   // restore the actual game position
    else previewLine(0);               // illustrate the line from its first move
  };
  document.querySelectorAll("#engineLine .lnmv").forEach((el) =>
    el.onclick = () => previewLine(+el.dataset.i));
}

// ---- Key moments: lead the review with up to three moments, and let the
// player retry a mistake on the board before seeing the answer. ----
let RETRY = null;   // {k, sel, done} while a retry is in progress

function renderKeyMoments(list) {
  const box = $("keymoments");
  if (!list || !list.length) { box.innerHTML = ""; return; }
  box.innerHTML = `<div class="kmhead">Key moments <span>start here, then step through the rest</span></div>
    <div class="kmlist">${list.map((k, i) => `
      <button class="km km-${esc(k.kind)}" data-i="${i}">
        <span class="kmno">${i + 1}</span>
        <span class="kmtext"><span class="kmtitle">${esc(k.title)}</span>
        <span class="kmmove">${esc(k.move_no)}${k.side === "w" ? "." : "…"} ${esc(k.san)}</span></span>
      </button>`).join("")}</div>`;
  box.querySelectorAll(".km").forEach((el) => el.onclick = () => showMoment(+el.dataset.i));
}

function markMoment(i) {
  document.querySelectorAll("#keymoments .km").forEach((el) =>
    el.classList.toggle("on", +el.dataset.i === i));
}

function showMoment(i) {
  const k = REVIEW && REVIEW.key_moments && REVIEW.key_moments[i];
  if (!k) return;
  if (k.kind === "good") {
    gotoPly(k.ply);
    markMoment(i);
    $("moveinfo").insertAdjacentHTML("afterbegin",
      `<div class="kmbanner good">${esc(k.title)}: ${k.cls === "Brilliant"
        ? "you found a sacrifice that works." : "you found the engine's top move here."}</div>`);
    return;
  }
  REVIEW_PLY = k.ply - 1;
  document.querySelectorAll("#movelist .mv").forEach((el) => el.classList.remove("sel"));
  RETRY = { k, sel: null, done: false };
  markMoment(i);
  fenToBoard(k.fen_before, prevMoveHl(k.ply - 1));
  drawArrows([]);
  const mv = `${k.move_no}${k.side === "w" ? "." : "…"}`;
  $("navLabel").textContent = `Before ${mv} ${k.san}`;
  $("moveinfo").innerHTML = `
    <div class="kmbanner">${esc(k.title)}</div>
    <div class="mibody">In the game you played <b>${esc(k.san)}</b> here. Can you find a better move?
      Click one of your pieces, then where it should go.</div>
    <div id="retryFb" class="retryfb"></div>
    <div class="kmactions">
      ${k.coach && k.coach.ask ? `<button id="kmHint" class="btn-ghost">Hint</button>` : ""}
      <button id="kmReveal" class="btn-ghost">Show what happened</button>
    </div>`;
  const hint = $("kmHint");
  if (hint) hint.onclick = () => {
    $("retryFb").innerHTML = `<div class="hintnote">💡 ${esc(k.coach.ask)}</div>`;
  };
  $("kmReveal").onclick = () => { gotoPly(k.ply); markMoment(i); };
}

// Highlight for the move that led to ply `ply` (1-based), or null at the start.
function prevMoveHl(ply) {
  const m = REVIEW && ply > 0 ? REVIEW.moves[ply - 1] : null;
  return m ? { from: m.uci.slice(0, 2), to: m.uci.slice(2, 4), san: m.san } : null;
}

function retryOwn(s) {
  if (!RETRY) return false;
  const fen = RETRY.k.fen_before, map = fenPieces(fen);
  return !!map[s] && (map[s] === map[s].toUpperCase()) === (fen.split(" ")[1] === "w");
}

function retrySquareClick(sq) {
  if (!RETRY || RETRY.done) return;
  const k = RETRY.k;
  const redraw = () => { fenToBoard(k.fen_before, REVIEW_VIEW && REVIEW_VIEW.hl); drawArrows([]); };
  if (RETRY.sel === null || retryOwn(sq)) {
    if (!retryOwn(sq)) return;
    RETRY.sel = sq === RETRY.sel ? null : sq;
    redraw();
    return;
  }
  const uci = withPromotion(fenPieces(k.fen_before), RETRY.sel, sq);
  RETRY.sel = null;
  if (!moveAllowed(k.fen_before, uci)) { redraw(); return; }   // not a legal target: drop it
  redraw();
  gradeRetry(k, uci);
}

async function gradeRetry(k, uci) {
  const retry = RETRY, review = REVIEW;
  $("retryFb").innerHTML = `<div class="loading" style="padding:10px"><div class="spinner"></div>Checking…</div>`;
  try {
    const r = await fetch(`/api/practice/grade?fen=${encodeURIComponent(k.fen_before)}&move=${uci}`
      + `&beginner=${REVIEW && REVIEW.beginner ? "true" : "false"}`);
    if (!retry || RETRY !== retry || REVIEW !== review) return;
    const g = await r.json();
    if (!retry || RETRY !== retry || REVIEW !== review) return;
    if (!r.ok) { $("retryFb").innerHTML = `<div class="warnnote">${esc(g.detail || "That move isn't legal here.")}</div>`; return; }
    drawArrows([{ from: uci.slice(0, 2), to: uci.slice(2, 4), color: "#6ea8df" }]);
    const good = ["Brilliant", "Best", "Excellent", "Good", "Book"].includes(g.cls);
    if (good) {
      retry.done = true;
      $("retryFb").innerHTML = `<div class="okbanner">✓ <b>${esc(g.played_san)}</b> works (${esc(g.cls.toLowerCase())}).
        ${g.played_uci === k.best_uci ? "That's the engine's top choice." : `The engine's top choice was ${esc(k.best_san)}.`}</div>
        ${g.praise ? praiseHtml(g.praise) : ""}`;
    } else {
      $("retryFb").innerHTML = `<div class="fbhead"><span class="tag cls-${esc(g.cls)}">${esc(g.cls)}</span> <b>${esc(g.played_san)}</b></div>
        ${g.coach ? coachHtml(g.coach) : `<div class="fbbody">${esc(g.comment)}</div>`}
        <div class="hintsm" style="margin-top:6px">Try another move, or press “Show what happened”.</div>`;
    }
  } catch (e) {
    if (!retry || RETRY !== retry || REVIEW !== review) return;
    $("retryFb").innerHTML = `<div class="warnnote">⚠ ${esc(e.message)}</div>`;
  }
}

// Play the engine's suggested line out on the board: show the position after
// line-move `idx`, with an arrow for that move. Driven by the engine-line chips.
function previewLine(idx) {
  if (!REVIEW || REVIEW_PLY === 0) return;
  const m = REVIEW.moves[REVIEW_PLY - 1];
  const fens = m && m.best_line_fens, ucis = m && m.best_line_uci;
  if (!fens || !fens.length) return;
  idx = Math.max(0, Math.min(fens.length - 1, idx));
  fenToBoard(fens[idx], { san: m.best_line[idx] });
  const u = ucis[idx];
  drawArrows([{ from: u.slice(0, 2), to: u.slice(2, 4), color: "#6ea8df" }]);
  // eval bar follows the line position (engine eval ~ move m's "before" eval).
  document.querySelectorAll("#engineLine .lnmv").forEach((el) =>
    el.classList.toggle("on", +el.dataset.i === idx));
  $("navLabel").textContent = `Engine line: ${m.best_line.slice(0, idx + 1).join(" ")}`;
}

$("navFirst").onclick = () => gotoPly(0);
$("navPrev").onclick = () => gotoPly(REVIEW_PLY - 1);
$("navNext").onclick = () => gotoPly(REVIEW_PLY + 1);
$("navLast").onclick = () => gotoPly(REVIEW ? REVIEW.moves.length : 0);
document.addEventListener("keydown", (e) => {
  if ($("review").classList.contains("hidden")) return;
  if (e.key === "Escape") { closeReview(); return; }
  const t = e.target;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
  if (e.key === "ArrowLeft") { gotoPly(REVIEW_PLY - 1); e.preventDefault(); }
  else if (e.key === "ArrowRight") { gotoPly(REVIEW_PLY + 1); e.preventDefault(); }
});

/* ===================== early/mid-game practice ===================== */
let P_DRILLS = [], P_IDX = 0, P_SEL = null, P_DONE = false, P_BUSY = false, P_FLIP = false;
let P_ARROWS = [], P_LAST = null;   // what the drill board shows after a graded move
let P_SCORE = { good: 0, total: 0 };
let P_ENGINE_OK = true, practiceLoaded = false;

async function loadPractice() {
  renderPersonal();                     // refresh from the latest report each visit
  loadDeck();
  if (practiceLoaded) return;
  try {
    const r = await fetch("/api/practice");
    const d = await r.json();
    P_ENGINE_OK = !!d.engine_available;
    renderGuide(d.guide);
    startDrills(d.drills);
    practiceLoaded = true;
  } catch (e) {
    $("guide").innerHTML = `<div class="errorbox">⚠ Could not load practice content.</div>`;
  }
}

function renderGuide(guide) {
  $("guide").innerHTML = guide.map((g) => `
    <div class="card guidecard">
      <h4><span class="gicon">${esc(g.icon)}</span> ${esc(g.title)}</h4>
      <p class="gblurb">${esc(g.blurb)}</p>
      <ul class="glist">${g.items.map((it) => `<li>${esc(it)}</li>`).join("")}</ul>
    </div>`).join("");
}

// Personalize the guide from the user's last analyzed report, if any.
function renderPersonal() {
  const box = $("practicePersonal");
  if (!LAST_REPORT || !LAST_REPORT.skills) { box.innerHTML = ""; return; }
  const scored = LAST_REPORT.skills.filter((s) => typeof s.score === "number" && skillHasData(s));
  const weak = scored.slice().sort((a, b) => a.score - b.score)[0];
  const op = LAST_REPORT.skills.find((s) => s.key === "openings");
  const worst = op && op.stats && op.stats.worst_opening;
  const tips = [];
  if (weak) tips.push(`Your lowest skill area is <b>${esc(weak.label)}</b> (${esc(weak.score)}) — keep its habits in mind while you drill.`);
  if (worst) tips.push(`Your toughest opening lately is <b>${esc(worst.name)}</b> (${esc(worst.score_pct)}% score) — revisit its plans below.`);
  if (!tips.length) { box.innerHTML = ""; return; }
  box.innerHTML = `<div class="card personalcard">
      <h4>For you, @${esc(LAST_REPORT.player.username)}</h4>${tips.map((t) => `<p>${t}</p>`).join("")}</div>`;
}

function startDrills(drills) {
  P_DRILLS = drills || [];
  P_IDX = 0; P_SCORE = { good: 0, total: 0 };
  if (!P_DRILLS.length) { $("drillCard").innerHTML = "<p>No drills available.</p>"; return; }
  loadDrill(0);
}

function parseFenBoard(fen) {
  const rows = fen.trim().split(/\s+/)[0].split("/");
  if (rows.length !== 8) return null;
  const map = {};
  for (let r = 0; r < 8; r++) {
    if (/\d\d/.test(rows[r])) return null;
    let file = 0; const rank = 8 - r;
    for (const ch of rows[r]) {
      if (/[1-8]/.test(ch)) file += +ch;
      else if (/[pnbrqkPNBRQK]/.test(ch)) {
        if (file >= 8) return null;
        map["abcdefgh"[file] + rank] = ch; file++;
      } else {
        return null;
      }
    }
    if (file !== 8) return null;
  }
  return map;
}

function fenPieces(fen) {
  return parseFenBoard(fen) || {};
}

// Draws a clickable practice board. Defaults to the drill board; the mistake
// deck passes its own element, selected square and click handler.
// `flip` is the board's default orientation (the side to move at the bottom);
// the player's Flip button turns it around.
function renderPBoard(fen, flip, opts = {}) {
  const boardEl = opts.el || $("pboard");
  const map = fenPieces(fen);
  const white = fen.split(" ")[1] === "w";
  drawBoard(boardEl, map, {
    flip: flip !== BOARD_FLIP[boardEl.id], fen,
    sel: "sel" in opts ? opts.sel : P_SEL,
    last: opts.last || null,
    onSquare: opts.onClick || pSquareClick,
    canDrag: (s) => !!map[s] && (map[s] === map[s].toUpperCase()) === white,
  });
}

function loadDrill(i) {
  P_IDX = i; P_SEL = null; P_DONE = false; P_BUSY = false; P_ARROWS = []; P_LAST = null;
  const d = P_DRILLS[i];
  P_FLIP = d.side === "black";
  drawDrillBoard();
  $("drillCounter").textContent = `Position ${i + 1} / ${P_DRILLS.length}`;
  $("drillTheme").textContent = d.theme;
  $("drillScore").textContent = P_SCORE.total ? `Score ${P_SCORE.good}/${P_SCORE.total}` : "";
  $("drillTurn").innerHTML = `<span class="turndot ${esc(d.side)}"></span>${d.side === "white" ? "White" : "Black"} to move — that's you. Click a piece, then its destination.`;
  $("drillPrompt").innerHTML = `<b>${esc(d.prompt)}</b>`;
  $("drillFeedback").innerHTML = P_ENGINE_OK ? ""
    : `<div class="warnnote">⚙ Stockfish isn't installed, so moves can't be graded. Install it to enable drill feedback.</div>`;
  $("drillHint").classList.toggle("hidden", !P_ENGINE_OK);
  $("drillReset").classList.add("hidden");
  $("drillNext").classList.add("hidden");
}

function drawDrillBoard() {
  const d = P_DRILLS[P_IDX];
  if (!d) return;
  renderPBoard(d.fen, P_FLIP, { last: P_LAST });
  if (P_ARROWS.length) drawArrowsOn($("pboard"), P_ARROWS, P_FLIP !== BOARD_FLIP.pboard);
}
BOARD_REDRAW.pboard = drawDrillBoard;

function pSquareClick(sq) {
  if (P_DONE || P_BUSY || !P_ENGINE_OK) return;
  const d = P_DRILLS[P_IDX];
  const map = fenPieces(d.fen);
  const sideWhite = d.side === "white";
  const own = (s) => map[s] && (map[s] === map[s].toUpperCase()) === sideWhite;
  if (P_SEL === null) {
    if (!own(sq)) return;                 // must pick one of your own pieces
    P_SEL = sq; drawDrillBoard(); return;
  }
  if (sq === P_SEL) { P_SEL = null; drawDrillBoard(); return; }
  if (own(sq)) { P_SEL = sq; drawDrillBoard(); return; }  // reselect
  const uci = withPromotion(map, P_SEL, sq);
  if (!moveAllowed(d.fen, uci)) { P_SEL = null; drawDrillBoard(); return; }
  submitDrill(uci);
}

async function submitDrill(uci) {
  const d = P_DRILLS[P_IDX];
  P_BUSY = true;
  $("drillFeedback").innerHTML = `<div class="loading" style="padding:14px"><div class="spinner"></div>Grading…</div>`;
  try {
    const r = await fetch(`/api/practice/grade?fen=${encodeURIComponent(d.fen)}&move=${uci}`);
    const g = await r.json();
    if (!r.ok) {
      $("drillFeedback").innerHTML = `<div class="warnnote">${esc((g && g.detail) || "Illegal move — try again.")}</div>`;
      P_SEL = null; drawDrillBoard();
      return;
    }
    P_DONE = true; P_SEL = null;
    const ok = ["Brilliant", "Best", "Excellent", "Good", "Book"].includes(g.cls);
    P_SCORE.total++; if (ok) P_SCORE.good++;
    P_ARROWS = [{ from: uci.slice(0, 2), to: uci.slice(2, 4), color: ok ? "#7cc66e" : "#e0934a" }];
    if (g.best_uci && g.best_uci !== g.played_uci)
      P_ARROWS.push({ from: g.best_uci.slice(0, 2), to: g.best_uci.slice(2, 4), color: "#6ea8df" });
    P_LAST = { from: uci.slice(0, 2), to: uci.slice(2, 4) };
    drawDrillBoard();
    renderDrillFeedback(g, d, ok);
    $("drillScore").textContent = `Score ${P_SCORE.good}/${P_SCORE.total}`;
    $("drillHint").classList.add("hidden");
    $("drillReset").classList.remove("hidden");
    $("drillNext").classList.remove("hidden");
    $("drillNext").textContent = P_IDX >= P_DRILLS.length - 1 ? "Restart ↻" : "Next position ›";
  } catch (e) {
    $("drillFeedback").innerHTML = `<div class="warnnote">⚠ ${esc(e.message)}</div>`;
  } finally {
    P_BUSY = false;
  }
}

function renderDrillFeedback(g, d, ok) {
  const ev = (g.eval_after / 100);
  const evalTxt = `${ev >= 0 ? "+" : ""}${ev.toFixed(1)}`;
  const showBest = g.best_uci && g.best_uci !== g.played_uci;
  const legend = `<div class="alegend"><span class="adot warn"></span>your move${
    showBest ? `<span class="adot best"></span>engine's pick (${esc(g.best_san)})` : ""}</div>`;
  $("drillFeedback").innerHTML = `
    <div class="fbhead"><span class="tag cls-${esc(g.cls)}">${esc(g.cls)}</span> <b>${esc(g.played_san)}</b>
      <span class="fbeval">eval ${evalTxt}</span></div>
    <div class="fbbody">${g.coach ? coachHtml(g.coach) : g.praise ? praiseHtml(g.praise) : esc(g.comment)}</div>
    <div class="fbprinciple"><b>Why this matters:</b> ${esc(d.principle)}</div>
    ${showBest ? legend : ""}`;
}

$("drillHint").onclick = () => {
  $("drillFeedback").innerHTML = `<div class="hintnote">💡 ${esc(P_DRILLS[P_IDX].hint)}</div>`;
};
$("drillReset").onclick = () => loadDrill(P_IDX);
$("drillNext").onclick = () => {
  if (P_IDX >= P_DRILLS.length - 1) { P_SCORE = { good: 0, total: 0 }; loadDrill(0); }
  else loadDrill(P_IDX + 1);
};

/* ===================== progress: habit and mistake cards ===================== */
// Everything a player builds up goes through `Progress`. It has two versions:
// with PROGRESS_STORE=server the server saves it (/api/trainer/*), and with
// "browser" this page saves it in IndexedDB and asks /api/progress/* to apply
// the rules. The server says which in <meta name="progress-store">.
//
//   applyReport(report)       saves a report's findings; the focus habit or null
//   due(user)                 {cards, saved, enabled}: up to 10 cards due now
//   answer(user, card, uci)   grades a move and reschedules the card
//   players()                 players with saved progress   (the rest: browser only)
//   focus(user)               works out the focus habit again
//   exportBackup()            everything saved here, as an object for a JSON file
//   importBackup(text)        merges a backup; how many records it changed
//   clear(user)               deletes one player's progress
const DECK_SIZE = 10;

const ServerProgress = {
  inBrowser: false,
  async applyReport(report) { return report.focus_habit; },
  async due(user) {
    const r = await fetch(`/api/trainer/due?${new URLSearchParams({ username: user, limit: DECK_SIZE })}`);
    const d = await r.json();
    if (!r.ok) throw new Error((d && d.detail) || "Could not load your deck.");
    return d;
  },
  async answer(user, card, uci) {
    const r = await fetch("/api/trainer/answer", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user, card_id: card.card_id, uci }),
    });
    const g = await r.json();
    if (!r.ok) throw new MoveRefused(g);
    return g;
  },
};

// The server answered, but wouldn't grade the move.
class MoveRefused extends Error {
  constructor(reply) {
    super(typeof (reply && reply.detail) === "string" ? reply.detail
      : "That move didn't work — try again.");
  }
}

// ---- IndexedDB ----
// Times are Unix seconds and usernames are lower case. Every write is one
// transaction, so it happens completely or not at all. A transaction ends by
// itself if it waits for anything but its own requests, so never fetch in one.
const STORES = {
  games: ["username", "uuid"],
  cards: ["username", "card_id"],
  habits: ["username", "habit_key", "started_at"],
};
const STORAGE_PROBLEM = "Progress can't be saved in this browser right now. Its storage may be "
  + "blocked (as in some private windows) or full. Reports and drills still work.";
class StorageProblem extends Error {
  constructor(cause) { super(STORAGE_PROBLEM); this.cause = cause; }
}
// The kind of transaction that last failed, or "". Reading still works when the
// storage is full, so only a successful write ends a problem with writing.
let STORAGE_FAILED = "";

const nowSeconds = () => Date.now() / 1000;
const playerKey = (name) => String(name).trim().replace(/^@/, "").toLowerCase();
const idbResult = (req) => new Promise((resolve, reject) => {
  req.onsuccess = () => resolve(req.result);
  req.onerror = () => reject(req.error);
});
// All of one player's keys: an array sorts after every string and number.
const ofPlayer = (user) => IDBKeyRange.bound([user], [user, []]);

let dbOpening = null;
function openDb() {
  if (dbOpening) return dbOpening;
  const opening = new Promise((resolve, reject) => {
    const req = indexedDB.open("chess-stats-progress", 1);   // throws where storage is off
    const timer = setTimeout(() => reject(new Error("storage didn't open")), 5000);
    req.onupgradeneeded = () => {
      for (const [name, keyPath] of Object.entries(STORES))
        req.result.createObjectStore(name, { keyPath });
    };
    req.onerror = () => { clearTimeout(timer); reject(req.error); };
    req.onsuccess = () => {
      clearTimeout(timer);
      const db = req.result;
      const forget = () => { if (dbOpening === opening) dbOpening = null; };
      db.onclose = forget;
      db.onversionchange = () => { forget(); db.close(); };
      resolve(db);
    };
  });
  opening.catch(() => { if (dbOpening === opening) dbOpening = null; });   // try again next time
  return (dbOpening = opening);
}

// Runs work({games, cards, habits}) in one transaction and returns its result
// once that is safely saved. Any failure undoes all of it.
async function inStorage(mode, work) {
  try {
    const names = Object.keys(STORES);
    let tx;
    try {
      tx = (await openDb()).transaction(names, mode);
    } catch (e) {
      if (!e || e.name !== "InvalidStateError") throw e;
      dbOpening = null;                     // the browser closed the connection: reopen it
      tx = (await openDb()).transaction(names, mode);
    }
    const saved = new Promise((resolve, reject) => {
      tx.oncomplete = resolve;
      tx.onabort = () => reject(tx.error || new Error("not saved"));
    });
    let out;
    try {
      out = await work(Object.fromEntries(names.map((n) => [n, tx.objectStore(n)])));
    } catch (e) {
      saved.catch(() => {});
      try { tx.abort(); } catch (_) { /* already undone */ }
      throw e;
    }
    await saved;
    if (mode === "readwrite" || STORAGE_FAILED === "readonly") STORAGE_FAILED = "";
    return out;
  } catch (e) {
    if (STORAGE_FAILED !== "readwrite") STORAGE_FAILED = mode;
    throw new StorageProblem(e);
  } finally {
    showStorageProblem();
  }
}

// Give up on an answer after this long. Stockfish itself is stopped sooner.
const ANSWER_SECONDS = 150;

async function postProgress(path, body, seconds) {
  const stop = new AbortController();
  const timer = seconds && setTimeout(() => stop.abort(), seconds * 1000);
  try {
    const r = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal: stop.signal,
    });
    const d = await r.json();
    if (!r.ok) throw new MoveRefused(d);
    return d;
  } catch (e) {
    if (e instanceof MoveRefused) throw e;
    throw new Error("Couldn't get an answer from the server. Please try again.");
  } finally {
    clearTimeout(timer);
  }
}

// ---- records ----
// The keys of CAUSES in chessstats/motifs.py. The server refuses any other.
const CAUSE_KEYS = ["walked_into_mate", "missed_mate", "hung_piece", "ignored_threat",
  "allowed_fork", "missed_free_piece", "missed_fork", "allowed_tactic", "threw_win",
  "clock_panic", "early_queen", "late_castle"];
const TOP_LEVEL = 7;             // a card at this level is retired
const FOCUS_GAMES = 1000, FOCUS_HABITS = 500;    // most the server takes
const CARD_FACTS = ["card_id", "fen", "best_uci", "best_san", "played_uci", "played_san", "cause",
  "what", "ask", "side", "cause_label", "kind", "prompt", "hints"];

const pickFields = (o, fields) => Object.fromEntries(fields.map((f) => [f, o[f] ?? null]));
const compare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
// A time for updated_at that is always later than the record's last one.
const laterThan = (old) => Math.max(nowSeconds(), old ? old.updated_at + 0.001 : 0);

const newestGames = (games) => games
  .sort((a, b) => compare(b.end_time, a.end_time) || compare(b.uuid, a.uuid))
  .slice(0, FOCUS_GAMES).map((g) => pickFields(g, ["uuid", "end_time", "causes"]));
const HABIT_FIELDS = ["habit_key", "started_at", "baseline_per_game", "status", "graduated_at"];
const habitsToSend = (habits) => habits
  .sort((a, b) => (b.status === "active") - (a.status === "active")
    || compare(b.started_at, a.started_at) || compare(a.habit_key, b.habit_key))
  .slice(0, FOCUS_HABITS).map((h) => pickFields(h, HABIT_FIELDS));

const LAST_PLAYER_KEY = "chessstats.lastPlayer";
function lastPlayer() {
  try { return localStorage.getItem(LAST_PLAYER_KEY); } catch (_) { return null; }
}
function rememberPlayer(user) {
  try {
    if (user) localStorage.setItem(LAST_PLAYER_KEY, user);
    else localStorage.removeItem(LAST_PLAYER_KEY);
  } catch (_) { /* Practice then opens the first saved player */ }
}

const SAVING = new Map();        // username -> applyReport under way

const BrowserProgress = {
  inBrowser: true,

  applyReport(report) {
    const facts = report.progress_facts;
    if (!facts) return Promise.resolve(null);     // no engine data in this one
    const user = playerKey(report.player.username);
    const job = (async () => {
      await inStorage("readwrite", async ({ games, cards }) => {
        const known = new Set((await idbResult(cards.getAllKeys(ofPlayer(user)))).map((k) => k[1]));
        const now = nowSeconds();
        for (const g of facts.games)
          games.put({ username: user, ...pickFields(g, ["uuid", "end_time", "causes"]) });
        for (const c of facts.cards) {
          if (known.has(c.card_id)) continue;     // it keeps its schedule
          cards.put({ username: user, ...pickFields(c, CARD_FACTS), level: 0, due_at: now,
            last_result: null, created_at: now, updated_at: now });
        }
      });
      if (LAST_REPORT === report) rememberPlayer(user);
      return this.focus(user);
    })();
    SAVING.set(user, job);
    const done = () => { if (SAVING.get(user) === job) SAVING.delete(user); };
    job.then(done, done);
    return job;
  },

  async focus(user) {
    // A second try, in case another tab changes the habits during the request.
    for (let attempt = 0; attempt < 2; attempt++) {
      const [games, habits] = await inStorage("readonly", async (s) => [
        newestGames(await idbResult(s.games.getAll(ofPlayer(user)))),
        habitsToSend(await idbResult(s.habits.getAll(ofPlayer(user))))]);
      if (!games.length) return null;
      const reply = await postProgress("/api/progress/focus", { games, habits }, 20);
      const outcome = await inStorage("readwrite", async (s) => {
        // Cleared meanwhile: don't bring a habit back.
        if (!await idbResult(s.games.count(ofPlayer(user)))) return "cleared";
        const stored = await idbResult(s.habits.getAll(ofPlayer(user)));
        if (JSON.stringify(habitsToSend(stored)) !== JSON.stringify(habits)) return "changed";
        for (const h of reply.changed_habits) {
          const old = stored.find((o) => o.habit_key === h.habit_key && o.started_at === h.started_at);
          s.habits.put({ username: user, ...pickFields(h, HABIT_FIELDS), updated_at: laterThan(old) });
        }
        return "saved";
      });
      if (outcome === "cleared") return null;
      if (outcome === "saved") return reply.focus_habit;
    }
    throw new Error("Your progress is changing in another tab. Run Analyze again to see your focus habit.");
  },

  async due(user) {
    // A report being saved may add cards or change the habit that comes first.
    await (SAVING.get(user) || Promise.resolve()).catch(() => {});
    const [cards, habits] = await inStorage("readonly", async (s) => [
      await idbResult(s.cards.getAll(ofPlayer(user))),
      await idbResult(s.habits.getAll(ofPlayer(user)))]);
    const active = habits.filter((h) => h.status === "active")
      .sort((a, b) => compare(b.started_at, a.started_at))[0];
    const later = (c) => (active && c.cause === active.habit_key ? 0 : 1);
    const now = nowSeconds();
    const due = cards.filter((c) => c.due_at !== null && c.due_at <= now)
      .sort((a, b) => later(a) - later(b) || compare(a.due_at, b.due_at)
        || compare(a.created_at, b.created_at) || compare(a.card_id, b.card_id));
    return { cards: due.slice(0, DECK_SIZE), saved: cards.length, enabled: true };
  },

  // Adds `unsaved` to the reply, with the reason, if the schedule wasn't changed.
  async answer(user, card, uci) {
    const g = await postProgress("/api/progress/answer",
      { card: pickFields(card, ["card_id", "fen", "best_uci", "what", "level"]), uci }, ANSWER_SECONDS);
    try {
      const counted = await inStorage("readwrite", async ({ cards }) => {
        const stored = await idbResult(cards.get([user, card.card_id]));
        if (!stored || ["level", "due_at", "updated_at"].some((f) => stored[f] !== card[f])) return false;
        cards.put({ ...stored, level: g.level,
          due_at: g.delay_seconds === null ? null : nowSeconds() + g.delay_seconds,
          last_result: g.correct ? "correct" : "wrong", updated_at: laterThan(stored) });
        return true;
      });
      if (!counted) g.unsaved = "This card was answered, changed or cleared somewhere else since "
        + "it was loaded, so its schedule wasn't changed.";
    } catch (e) {
      g.unsaved = "This answer couldn't be saved, so the card stays due.";
    }
    return g;
  },

  players() {
    return inStorage("readonly", async (stores) => {
      const found = new Set();
      for (const store of Object.values(stores)) {
        let from = null, cursor;             // jump from one player to the next
        while ((cursor = await idbResult(store.openKeyCursor(from)))) {
          found.add(cursor.key[0]);
          from = IDBKeyRange.lowerBound([cursor.key[0], []]);
        }
      }
      return [...found].sort();
    });
  },

  exportBackup() {
    return inStorage("readonly", async (s) => ({
      format: BACKUP_FORMAT, version: BACKUP_VERSION, exported_at: nowSeconds(),
      games: await idbResult(s.games.getAll()),
      cards: await idbResult(s.cards.getAll()),
      habits: await idbResult(s.habits.getAll()),
    }));
  },

  async importBackup(text) {
    const backup = readBackup(text, nowSeconds());     // throws before anything is written
    return inStorage("readwrite", async (s) => {
      const changed = { games: 0, cards: 0, habits: 0 };
      const keyOf = (name, r) => JSON.stringify(STORES[name].map((f) => r[f]));
      const merged = {}, added = new Set();
      for (const name of Object.keys(STORES)) {
        const here = new Map((await idbResult(s[name].getAll())).map((r) => [keyOf(name, r), r]));
        for (const r of backup[name]) {
          const old = here.get(keyOf(name, r));
          // The later copy of a card or habit wins. A game is a fact: keep ours.
          if (old && (name === "games" || r.updated_at <= old.updated_at)) continue;
          s[name].put(r);
          here.set(keyOf(name, r), r);
          if (!old) added.add(r);
          changed[name]++;
        }
        merged[name] = [...here.values()];
      }
      // Two active habits for one player: the one started first stays.
      for (const user of new Set(backup.habits.map((h) => h.username))) {
        merged.habits.filter((h) => h.username === user && h.status === "active")
          .sort((a, b) => compare(a.started_at, b.started_at) || compare(a.habit_key, b.habit_key))
          .slice(1).forEach((h) => {
            s.habits.delete([user, h.habit_key, h.started_at]);
            if (added.has(h)) changed.habits--;      // it was never here
          });
      }
      return changed;
    });
  },

  clear(user) {
    return inStorage("readwrite", async (stores) => {
      for (const store of Object.values(stores)) store.delete(ofPlayer(user));
    });
  },
};

// ---- backup files ----
// A backup may come from anyone, so it is checked in full before anything is
// saved, and only the fields named here are copied out of it.
const BACKUP_FORMAT = "chess-stats-progress", BACKUP_VERSION = 1;
const BACKUP_MAX_BYTES = 100 * 1024 * 1024;
const DAY_SECONDS = 86400;

const isText = (max) => (v) => typeof v === "string" && v.length <= max;
const isTextOrNull = (max) => (v) => v === null || isText(max)(v);
const isMatch = (re) => (v) => typeof v === "string" && re.test(v);
const isBetween = (lo, hi) => (v) => typeof v === "number" && v >= lo && v <= hi;
const isWhole = (hi) => (v) => Number.isInteger(v) && v >= 0 && v <= hi;
const isOneOf = (...values) => (v) => values.includes(v);
const isPlain = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const isMove = isMatch(/^[a-h][1-8][a-h][1-8][qrbn]?$/);

// A position the boards can draw. The server checks that it can be played.
function isPosition(fen) {
  if (!isMatch(/^[pnbrqkPNBRQK1-8/]+ [wb] (-|[KQkq]{1,4}) (-|[a-h][36]) \d{1,4} \d{1,4}$/)(fen)
      || fen.length > 100) return false;
  const rows = fen.split(" ")[0].split("/");
  const width = (row) => [...row].reduce((n, ch) => n + (/\d/.test(ch) ? +ch : 1), 0);
  return rows.length === 8 && rows.every((row) => width(row) === 8)
    && ["K", "k"].every((king) => rows.join("").split(king).length === 2);
}

function backupRules(now) {
  const username = isMatch(/^[a-z0-9_-]{1,50}$/);
  // These come from the server or chess.com, so they can't be in the future.
  // Ones that are would stop a habit from ever moving on.
  const past = isBetween(0, now + DAY_SECONDS);
  const time = isBetween(0, 1e11);
  return {
    games: {
      username, uuid: isMatch(/^[\w.:-]{1,100}$/),
      end_time: (v) => Number.isInteger(v) && past(v),
      causes: (v) => isPlain(v) && Object.entries(v).every(
        ([key, n]) => CAUSE_KEYS.includes(key) && isWhole(1000)(n)),
    },
    cards: {
      username, card_id: isMatch(/^[0-9a-f]{40}$/), fen: isPosition,
      best_uci: isMove, best_san: isTextOrNull(20), played_uci: isMove, played_san: isTextOrNull(20),
      cause: isOneOf(null, ...CAUSE_KEYS), what: isTextOrNull(2000), ask: isTextOrNull(2000),
      side: isOneOf("white", "black"), cause_label: isTextOrNull(100), kind: isTextOrNull(100),
      prompt: isText(200),
      hints: (v) => Array.isArray(v) && v.length <= 3 && v.every(isText(2000)),
      level: isWhole(TOP_LEVEL),
      due_at: (v, card) => (card.level === TOP_LEVEL ? v === null : time(v)),
      last_result: isOneOf(null, "correct", "wrong"), created_at: time, updated_at: time,
    },
    habits: {
      username, habit_key: isOneOf(...CAUSE_KEYS), started_at: past,
      baseline_per_game: isBetween(0, 1000), status: isOneOf("active", "graduated"),
      graduated_at: (v, habit) => (habit.status === "graduated" ? past(v) : v === null),
      updated_at: time,
    },
  };
}

// The records in a backup file, or an Error that says what is wrong with it.
function readBackup(text, now) {
  let data;
  try { data = JSON.parse(text); } catch (_) { data = null; }
  if (!isPlain(data) || data.format !== BACKUP_FORMAT) throw new Error("That file isn't a Chess Stats backup.");
  if (data.version !== BACKUP_VERSION)
    throw new Error("That backup was made by a different version of Chess Stats.");
  const out = {};
  for (const [name, fields] of Object.entries(backupRules(now))) {
    if (!Array.isArray(data[name])) throw new Error(`That backup is damaged: it has no list of ${name}.`);
    const seen = new Set();
    out[name] = data[name].map((r, i) => {
      const bad = !isPlain(r) ? "record" : Object.keys(fields).find((f) => !fields[f](r[f], r));
      if (["end_time", "started_at", "graduated_at"].includes(bad) && r[bad] > now)
        throw new Error("That backup has dates in the future. Is the date on this computer right?");
      if (bad) throw new Error(`That backup can't be used: bad ${bad} in ${name}, item ${i + 1}.`);
      const key = STORES[name].map((f) => r[f]).join("\n");
      if (seen.has(key)) throw new Error(`That backup can't be used: ${name}, item ${i + 1} is a repeat.`);
      seen.add(key);
      return pickFields(r, Object.keys(fields));
    });
  }
  // This page's clock set these, and it may have been wrong. A time far ahead
  // would hide a card, or beat every later change to it.
  for (const c of out.cards) {
    c.side = c.fen.split(" ")[1] === "w" ? "white" : "black";
    if (c.due_at !== null) c.due_at = Math.min(c.due_at, now + 90 * DAY_SECONDS);
    c.created_at = Math.min(c.created_at, now);
  }
  for (const r of [...out.cards, ...out.habits]) r.updated_at = Math.min(r.updated_at, now);
  return out;
}

const Progress = (() => {
  const meta = document.querySelector('meta[name="progress-store"]');
  return meta && meta.content === "browser" ? BrowserProgress : ServerProgress;
})();

// Save what a report found, then show the focus habit if that report is still
// on screen. Never holds up the report. `focusReady` lets a game review wait.
function saveProgress(report) {
  if (Progress.inBrowser) report.focusReady = showFocusFrom(Progress.applyReport(report), report);
}

async function showFocusFrom(working, report) {
  let problem = "";
  try {
    report.focus_habit = await working;
  } catch (e) {
    problem = e.message;
  }
  if (LAST_REPORT !== report) return;
  renderFocus(report.focus_habit);
  if (problem) {
    $("focusHabit").innerHTML = `<div class="warnnote focusnote">${esc(problem)}</div>`;
    $("focusHabit").classList.remove("hidden");
  }
  // Waiting on the Practice tab for the first cards? Show them.
  if (VIEW !== "practice") return;
  if (!D_CARDS.length) loadDeck();
  else { await loadPlayers(); renderProgressControls(); }
}

/* ===================== your mistakes (spaced repetition) ===================== */
// Positions where the player went wrong in their own games, from `Progress`.
// Reuses the drill board.
const DECK_EMPTY = "Play and analyze a few games with Deep analysis on to build your deck.";
let D_USER = null, D_CARDS = [], D_IDX = 0, D_SEL = null, D_DONE = false, D_BUSY = false;
let D_HINTS = 0, D_SCORE = { good: 0, total: 0 };
let D_ARROWS = [], D_LAST = null, D_SKIPPED = 0;
let D_RUN = 0;                   // bumped to drop replies meant for an earlier deck
let D_ASK = 0;                   // the same, for choosing whose deck to load
let D_PICK = null;               // the player chosen in the picker
let SAVED_PLAYERS = [];          // players with progress in this browser
let CLEAR_USER = null;           // whose progress the open "Clear" confirmation is about

function deckUser() {
  const reported = LAST_REPORT && LAST_REPORT.player ? LAST_REPORT.player.username : null;
  if (!Progress.inBrowser) return reported;
  if (D_PICK || reported) return D_PICK || playerKey(reported);
  const last = lastPlayer();
  return SAVED_PLAYERS.includes(last) ? last : SAVED_PLAYERS[0] || null;
}

function deckMessage(html) {
  $("deckBody").classList.add("hidden");
  $("deckEmpty").classList.remove("hidden");
  $("deckEmpty").innerHTML = html;
  $("deckCounter").textContent = "Your deck";
  $("deckTheme").textContent = "";
}

const DECK_NO_STORAGE = "Your deck isn't available while progress can't be saved.";
const DECK_LOADING = `<div class="loading" style="padding:4px 0"><div class="spinner"></div>Loading your deck…</div>`;

// False if the browser's storage can't be read.
async function loadPlayers() {
  try {
    SAVED_PLAYERS = await Progress.players();
    return true;
  } catch (e) {
    SAVED_PLAYERS = [];
    return false;
  }
}

async function loadDeck(force = false) {
  const ask = ++D_ASK;
  let readable = true;
  if (Progress.inBrowser) {
    if (force) { D_RUN++; D_CARDS = []; }
    if (!D_CARDS.length) deckMessage(DECK_LOADING);
    readable = await loadPlayers();
    if (ask !== D_ASK) return;
  }
  const user = deckUser();
  // Keep an in-progress session when coming back to the tab.
  if (!force && user && user === D_USER && D_CARDS.length) { renderProgressControls(); return; }
  const run = ++D_RUN;
  D_USER = user; D_CARDS = []; D_IDX = 0; D_SCORE = { good: 0, total: 0 };
  D_SKIPPED = 0; D_BUSY = false;
  $("deckScore").textContent = "";
  renderProgressControls();
  if (!readable) { deckMessage(DECK_NO_STORAGE); return; }
  if (!user) { deckMessage(DECK_EMPTY); return; }
  deckMessage(DECK_LOADING);
  try {
    const d = await Progress.due(user);
    if (run !== D_RUN) return;
    if (d.enabled === false) { deckMessage("Your mistake deck is turned off on this server."); return; }
    D_CARDS = d.cards || [];
    if (!D_CARDS.length) {
      deckMessage(d.saved > 0
        ? "No cards are due right now. The ones you've answered come back on their schedule."
        : d.saved === 0 ? DECK_EMPTY
        : "No cards are due right now. If you already have a deck, answered cards come back on their schedule; otherwise play and analyze a few games with Deep analysis on to build one.");
      return;
    }
    loadCard(0);
  } catch (e) {
    if (run !== D_RUN) return;
    deckMessage(`<div class="warnnote">⚠ ${esc(e.message)}</div>`);
  }
}

function deckFinished() {
  const s = D_SCORE;
  deckMessage(`<p>That's every card due for now — ${s.good} of ${s.total} solved${
      D_SKIPPED ? `, ${D_SKIPPED} skipped` : ""}.
      Cards you missed come back in about ten minutes; the rest return over the coming days.</p>
    <button id="deckAgain" class="btn-ghost">Check for due cards</button>`);
  $("deckAgain").onclick = () => loadDeck(true);
}

function drawDeckBoard() {
  const c = D_CARDS[D_IDX];
  if (!c) return;
  renderPBoard(c.fen, c.side === "black", { el: $("dboard"), sel: D_SEL, onClick: dSquareClick, last: D_LAST });
  if (D_ARROWS.length) drawArrowsOn($("dboard"), D_ARROWS, (c.side === "black") !== BOARD_FLIP.dboard);
}
BOARD_REDRAW.dboard = drawDeckBoard;

function loadCard(i) {
  D_IDX = i; D_SEL = null; D_DONE = false; D_HINTS = 0; D_ARROWS = []; D_LAST = null;
  const c = D_CARDS[i];
  $("deckEmpty").classList.add("hidden");
  $("deckBody").classList.remove("hidden");
  drawDeckBoard();
  $("deckCounter").textContent = `Card ${i + 1} / ${D_CARDS.length}`;
  $("deckTheme").textContent = c.cause_label || "";
  $("deckScore").textContent = D_SCORE.total ? `Solved ${D_SCORE.good}/${D_SCORE.total}` : "";
  $("deckTurn").innerHTML = `<span class="turndot ${esc(c.side)}"></span>${c.side === "white" ? "White" : "Black"} to move — you, in one of your games. Click a piece, then its destination.`;
  $("deckPrompt").innerHTML = `<b>${esc(c.prompt)}</b>`;
  $("deckHints").innerHTML = "";
  $("deckFeedback").innerHTML = "";
  $("deckHint").classList.remove("hidden");
  $("deckHint").textContent = "Show hint";
  $("deckHint").disabled = false;
  $("deckNext").classList.add("hidden");
}

function dSquareClick(sq) {
  if (D_DONE || D_BUSY) return;
  const c = D_CARDS[D_IDX];
  const map = fenPieces(c.fen);
  const sideWhite = c.side === "white";
  const own = (s) => map[s] && (map[s] === map[s].toUpperCase()) === sideWhite;
  if (D_SEL === null || own(sq)) {
    D_SEL = own(sq) && sq !== D_SEL ? sq : null;
    drawDeckBoard(); return;
  }
  const uci = withPromotion(map, D_SEL, sq);
  if (!moveAllowed(c.fen, uci)) { D_SEL = null; drawDeckBoard(); return; }
  submitCard(uci);
}

async function submitCard(uci) {
  const c = D_CARDS[D_IDX], run = D_RUN;
  D_BUSY = true;
  $("deckNext").classList.add("hidden");
  $("deckFeedback").innerHTML = `<div class="loading" style="padding:14px"><div class="spinner"></div>Checking…</div>`;
  try {
    const g = await Progress.answer(D_USER, c, uci);
    if (run !== D_RUN) return;      // saved, but another deck is on screen now
    D_DONE = true; D_SEL = null;
    D_SCORE.total++; if (g.correct) D_SCORE.good++;
    D_ARROWS = [{ from: uci.slice(0, 2), to: uci.slice(2, 4), color: g.correct ? "#7cc66e" : "#e0934a" }];
    if (!g.correct && g.best_uci && g.best_uci.slice(0, 4) !== uci.slice(0, 4))
      D_ARROWS.push({ from: g.best_uci.slice(0, 2), to: g.best_uci.slice(2, 4), color: "#6ea8df" });
    D_LAST = { from: uci.slice(0, 2), to: uci.slice(2, 4) };
    drawDeckBoard();
    renderCardFeedback(g, c);
    $("deckScore").textContent = `Solved ${D_SCORE.good}/${D_SCORE.total}`;
    $("deckHint").classList.add("hidden");
    $("deckNext").classList.remove("hidden");
    $("deckNext").textContent = D_IDX >= D_CARDS.length - 1 ? "Finish ›" : "Next card ›";
  } catch (e) {
    if (run !== D_RUN) return;
    const refused = e instanceof MoveRefused;
    $("deckFeedback").innerHTML = `<div class="warnnote">${refused ? "" : "⚠ "}${esc(e.message)}</div>`;
    if (refused || Progress.inBrowser) { D_SEL = null; drawDeckBoard(); }
    if (Progress.inBrowser) {       // a restored card may be one the server never accepts
      $("deckNext").classList.remove("hidden");
      $("deckNext").textContent = "Skip this card ›";
    }
  } finally {
    if (run === D_RUN) D_BUSY = false;
  }
}

function nextDueText(g) {
  if (g.retired) return "Retired — you've learned this one.";
  const d = g.next_due_days;
  if (d === null || d === undefined) return "";
  if (d < 1 / 24) return "This card comes back in about ten minutes.";
  const days = Math.round(d);
  return `This card comes back in ${days} day${days === 1 ? "" : "s"}.`;
}

function renderCardFeedback(g, c) {
  const verdict = g.correct
    ? `<span class="tag deckok">Solved</span>`
    : `<span class="tag deckmiss">Not yet</span>`;
  const cls = g.cls ? `<span class="tag cls-${esc(g.cls)}">${esc(g.cls)}</span>` : "";
  const body = g.coach ? coachHtml(g.coach)
    : g.praise ? praiseHtml(g.praise)
    : g.comment ? esc(g.comment)
    : g.correct ? `${esc(g.played_san)} is the move the engine found in your game.`
    : `The engine's move here was <b>${esc(g.best_san)}</b>.`;
  const legend = !g.correct && g.best_san
    ? `<div class="alegend"><span class="adot warn"></span>your move<span class="adot best"></span>better move (${esc(g.best_san)})</div>` : "";
  $("deckFeedback").innerHTML = `
    <div class="fbhead">${verdict}${cls} <b>${esc(g.played_san)}</b>
      <span class="fbeval">${g.unsaved ? "" : esc(nextDueText(g))}</span></div>
    ${g.unsaved ? `<div class="warnnote unsaved">${esc(g.unsaved)}</div>` : ""}
    <div class="fbbody">${body}</div>
    ${g.what ? `<div class="fbprinciple"><b>In your game, ${esc(c.played_san)}:</b> ${esc(g.what)}</div>` : ""}
    ${legend}`;
}

$("deckHint").onclick = () => {
  const c = D_CARDS[D_IDX];
  if (!c || D_HINTS >= c.hints.length) return;
  D_HINTS++;
  $("deckHints").innerHTML = c.hints.slice(0, D_HINTS)
    .map((h, i) => `<div class="hintnote">💡 <b>Hint ${i + 1}.</b> ${esc(h)}</div>`).join("");
  $("deckHint").textContent = D_HINTS >= c.hints.length ? "No more hints" : "Another hint";
  $("deckHint").disabled = D_HINTS >= c.hints.length;
};
$("deckNext").onclick = () => {
  if (D_BUSY) return;
  if (!D_DONE) D_SKIPPED++;
  if (D_IDX >= D_CARDS.length - 1) deckFinished();
  else loadCard(D_IDX + 1);
};

/* ---- progress kept in this browser: player picker, backup, restore, clear ---- */
function showStorageProblem() {
  $("progressProblem").textContent = STORAGE_FAILED ? STORAGE_PROBLEM : "";
  $("progressProblem").classList.toggle("hidden", !STORAGE_FAILED);
}

function progressStatus(text, failed = false) {
  $("progressStatus").textContent = text;
  $("progressStatus").classList.toggle("failed", failed);
}

// Who is shown, and what can be done with what is saved.
function renderProgressControls() {
  if (!Progress.inBrowser) return;
  const names = [...new Set([...SAVED_PLAYERS, ...(D_USER ? [D_USER] : [])])].sort();
  $("playerPickRow").classList.toggle("hidden", names.length < 2);
  $("playerPick").innerHTML = names.map((n) =>
    `<option value="${esc(n)}"${n === D_USER ? " selected" : ""}>${esc(n)}</option>`).join("");
  $("backupBtn").disabled = !SAVED_PLAYERS.length;
  $("clearBtn").disabled = !SAVED_PLAYERS.includes(D_USER);
  if (CLEAR_USER !== D_USER) closeClearConfirm();
}

function closeClearConfirm() {
  CLEAR_USER = null;
  $("clearConfirm").classList.add("hidden");
  $("clearBtn").setAttribute("aria-expanded", "false");
}

function bindProgressControls() {
  $("progressBox").classList.remove("hidden");
  $("playerPick").onchange = () => {
    D_PICK = $("playerPick").value;
    rememberPlayer(D_PICK);
    progressStatus("");
    loadDeck(true);
  };

  $("backupBtn").onclick = async () => {
    try {
      const backup = await Progress.exportBackup();
      // Not SAVED_PLAYERS: another tab may have changed what is saved.
      const names = [...new Set([...backup.games, ...backup.cards, ...backup.habits]
        .map((r) => r.username))];
      if (!names.length) { progressStatus("There is no saved progress to back up."); return; }
      const url = URL.createObjectURL(new Blob([JSON.stringify(backup)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `chess-stats-backup-${new Date().toISOString().slice(0, 10)}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      progressStatus(`Backup downloaded. It holds the progress of ${
        names.length === 1 ? names[0] : `all ${names.length} players saved here`}.`);
    } catch (e) {
      progressStatus("The backup couldn't be made. " + e.message, true);
    }
  };

  $("restoreBtn").onclick = () => $("restoreFile").click();
  $("restoreFile").onchange = async () => {
    const file = $("restoreFile").files[0];
    $("restoreFile").value = "";            // so the same file can be chosen again
    if (!file) return;
    progressStatus("Restoring…");
    try {
      if (file.size > BACKUP_MAX_BYTES) throw new Error("That file is too big to be a Chess Stats backup.");
      const n = await Progress.importBackup(await file.text());
      const total = n.games + n.cards + n.habits;
      progressStatus(total ? `Backup restored: ${n.games} games, ${n.cards} cards and ${n.habits} habits added or updated.`
        : "Nothing to restore: this browser already has everything in that backup.");
    } catch (e) {
      progressStatus(`${e.message} Nothing was changed.`, true);
      return;
    }
    loadDeck(true);
    // The habit on the Analysis tab may have changed too.
    const report = LAST_REPORT;
    if (report && report.progress_facts)
      report.focusReady = showFocusFrom(Progress.focus(playerKey(report.player.username)), report);
  };

  $("clearBtn").onclick = () => {
    if (CLEAR_USER) { closeClearConfirm(); return; }
    CLEAR_USER = D_USER;
    $("clearText").textContent = `Delete the saved games, focus habits and mistake cards of ${CLEAR_USER} from this browser? This can't be undone.`;
    $("clearConfirm").classList.remove("hidden");
    $("clearBtn").setAttribute("aria-expanded", "true");
    $("clearNo").focus();
  };
  const cancel = () => { closeClearConfirm(); $("clearBtn").focus(); };
  $("clearNo").onclick = cancel;
  $("clearConfirm").addEventListener("keydown", (e) => { if (e.key === "Escape") cancel(); });
  $("clearYes").onclick = async () => {
    const user = CLEAR_USER;
    closeClearConfirm();
    $("progressStatus").focus();            // the buttons may be disabled after this
    try {
      await Progress.clear(user);
    } catch (e) {
      progressStatus(`Nothing was cleared. ${e.message}`, true);
      return;
    }
    progressStatus(`The progress of ${user} was cleared from this browser.`);
    if (D_PICK === user) D_PICK = null;
    if (lastPlayer() === user) rememberPlayer(null);
    if (LAST_REPORT && playerKey(LAST_REPORT.player.username) === user) {
      LAST_REPORT.focus_habit = null;
      renderFocus(null);
    }
    loadDeck(true);
  };
}
if (Progress.inBrowser) bindProgressControls();

/* ===================== analysis board (sandbox) ===================== */
const START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
let S_INIT = false;
let S_MODE = "setup";    // "setup" | "play"
let S_MAP = {};          // setup-mode piece map {square: "P"|"k"|...}
let S_TOOL = null;       // selected palette piece, "erase", or null
let S_FEN = START_FEN;   // current play-mode position (after the last move)
let S_VIEW = null;       // index in S_HIST of the earlier move on screen, or null for S_FEN
let S_SEL = null;        // selected from-square in play mode
let S_BUSY = false, S_ENGINE_OK = true;   // S_BUSY: a move is being graded
let S_REQ = 0;           // bumped to drop the reply to a request that no longer applies
let S_HIST = [];         // {label, cls, fenBefore, fenAfter, last, status, over, feedback}

// Looking back at an earlier move? Moves are played from the position on screen.
const sBrowsing = () => S_MODE === "play" && S_VIEW !== null;
const sViewFen = () => (S_VIEW === null ? S_FEN : S_HIST[S_VIEW].fenAfter);
// The move that led to the position on screen (undefined before the first move).
const sViewMove = () => S_HIST[S_VIEW === null ? S_HIST.length - 1 : S_VIEW];
// No moves while one is being graded, or once the game on screen has ended.
const sLocked = () => S_BUSY || !!(sViewMove() && sViewMove().over);

function initSandbox() {
  if (S_INIT) return;
  S_INIT = true;
  S_MAP = fenPieces(START_FEN);
  buildPalette();
  bindSandbox();
  renderSandbox();
}

function buildPalette() {
  const tools = ["K", "Q", "R", "B", "N", "P", "k", "q", "r", "b", "n", "p"];
  $("sPalette").innerHTML = tools.map((t) =>
    `<button class="pal" data-t="${t}" title="Place: click a square"><span class="pc ${pieceClass(t)}"></span></button>`).join("") +
    `<button class="pal" data-t="erase" title="Remove pieces">✖</button>`;
  $("sPalette").querySelectorAll(".pal").forEach((b) => b.onclick = () => {
    S_TOOL = S_TOOL === b.dataset.t ? null : b.dataset.t;
    $("sPalette").querySelectorAll(".pal").forEach((el) =>
      el.classList.toggle("on", el.dataset.t === S_TOOL));
  });
}

function renderSBoard() {
  const setup = S_MODE === "setup";
  const fen = sViewFen();
  const map = setup ? S_MAP : fenPieces(fen);
  const whiteToMove = fen.split(" ")[1] === "w";
  const move = setup ? null : sViewMove();
  $("sboard").classList.toggle("browsing", sBrowsing());
  drawBoard($("sboard"), map, {
    flip: BOARD_FLIP.sboard,
    fen: setup ? null : fen,
    sel: setup ? null : S_SEL,
    last: move ? move.last : null,
    onSquare: sSquareClick,
    onDrop: sDrop,
    canDrag: (sq) => setup || (!sLocked() && !!map[sq] && (map[sq] === map[sq].toUpperCase()) === whiteToMove),
  });
  // An earlier move always gets an arrow. The latest one only if it was weak:
  // the highlight already shows it.
  if (move && (sBrowsing() || !isGoodMove(move.cls)))
    drawArrowsOn($("sboard"), [{ ...move.last, color: moveColor(move.cls) }], BOARD_FLIP.sboard);
}
BOARD_REDRAW.sboard = renderSBoard;

// `cls` is a move's grade, or null when it wasn't graded.
const isGoodMove = (cls) => !cls || ["Brilliant", "Best", "Excellent", "Good", "Book"].includes(cls);
const moveColor = (cls) => (!cls ? "#6ea8df" : isGoodMove(cls) ? "#7cc66e" : "#e0934a");

function sDrop(from, to) {
  if (S_MODE === "setup") {
    S_MAP[to] = S_MAP[from];
    delete S_MAP[from];
    renderSBoard();
    return;
  }
  if (sLocked()) return;
  const fen = sViewFen();
  const uci = withPromotion(fenPieces(fen), from, to);
  S_SEL = null;
  renderSBoard();              // clears the selection and move hints
  if (moveAllowed(fen, uci)) submitSandboxMove(uci);
}

function renderSandbox() {
  renderSBoard();
  renderSHistory();
  const setup = S_MODE === "setup";
  $("sSetup").classList.toggle("hidden", !setup);
  $("sPlayCtl").classList.toggle("hidden", setup);
  $("sModeLabel").textContent = setup ? "Setup" : "Play";
  updateSandboxBar();
}

function updateSandboxBar() {
  if (S_MODE === "setup") {
    $("sTurn").textContent = "Place pieces, then press “Play from here”";
    $("sStatus").textContent = "";
    $("sBrowse").classList.add("hidden");
    return;
  }
  const fen = sViewFen();
  const w = fen.split(" ")[1] === "w";
  $("sTurn").innerHTML =
    `<span class="turndot ${w ? "white" : "black"}"></span> ${w ? "White" : "Black"} to move`;
  $("sFenOut").textContent = fen;
  const move = sViewMove();
  $("sStatus").textContent = S_BUSY ? (S_ENGINE_OK ? "Grading…" : "") : move ? move.status : "";
  // Undo takes back the latest move, so it's off while another one is on screen
  // (but it can always cancel a move that's still being graded).
  $("sUndo").disabled = sBrowsing() && !S_BUSY;
  $("sUndo").title = $("sUndo").disabled ? "Go back to the current position to undo" : "";
  $("sLive").disabled = S_BUSY;
  $("sBrowse").classList.toggle("hidden", !sBrowsing());
  if (sBrowsing()) {
    const later = S_HIST.length - 1 - S_VIEW;
    $("sBrowseText").innerHTML = `<b>Earlier position</b>, after ${esc(move.label)}. Playing a move here
      replaces the ${later === 1 ? "move" : `${later} moves`} after it.`;
  }
}

function sNote(msg) {
  $("sFeedback").innerHTML = `<div class="warnnote">${esc(msg)}</div>`;
}

function sSquareClick(sq) {
  if (S_MODE === "setup") {
    if (S_TOOL === "erase" || (!S_TOOL && S_MAP[sq]) || S_MAP[sq] === S_TOOL) delete S_MAP[sq];
    else if (S_TOOL) S_MAP[sq] = S_TOOL;
    renderSBoard();
    return;
  }
  if (sLocked()) return;
  const fen = sViewFen();
  const map = fenPieces(fen);
  const whiteToMove = fen.split(" ")[1] === "w";
  const own = (s) => map[s] && (map[s] === map[s].toUpperCase()) === whiteToMove;
  if (S_SEL === null) {
    if (!own(sq)) return;               // pick up a piece of the side to move
    S_SEL = sq; renderSBoard(); return;
  }
  if (sq === S_SEL) { S_SEL = null; renderSBoard(); return; }
  if (own(sq)) { S_SEL = sq; renderSBoard(); return; }   // reselect
  const uci = withPromotion(map, S_SEL, sq);
  if (!moveAllowed(fen, uci)) { S_SEL = null; renderSBoard(); return; }
  submitSandboxMove(uci);
}

// FEN for the set-up position. Castling rights are granted only where a king
// and rook still sit on their home squares; the server validates the rest.
function setupFen() {
  let fen = "";
  for (let r = 8; r >= 1; r--) {
    let empty = 0;
    for (let f = 0; f < 8; f++) {
      const ch = S_MAP["abcdefgh"[f] + r];
      if (ch) { if (empty) { fen += empty; empty = 0; } fen += ch; }
      else empty++;
    }
    if (empty) fen += empty;
    if (r > 1) fen += "/";
  }
  let c = "";
  if (S_MAP.e1 === "K") { if (S_MAP.h1 === "R") c += "K"; if (S_MAP.a1 === "R") c += "Q"; }
  if (S_MAP.e8 === "k") { if (S_MAP.h8 === "r") c += "k"; if (S_MAP.a8 === "r") c += "q"; }
  return `${fen} ${$("sSideSel").value} ${c || "-"} - 0 1`;
}

async function enterPlay() {
  const fen = setupFen();
  const req = ++S_REQ;
  try {
    const r = await fetch("/api/board/validate?fen=" + encodeURIComponent(fen));
    const v = await r.json();
    if (req !== S_REQ) return;
    if (setupFen() !== fen) {  // edited since: this answer is for the old position
      sNote("The board changed while it was being checked. Press Play from here again.");
      return;
    }
    if (!v.valid) { sNote("⚠ " + v.reason); return; }
    S_ENGINE_OK = !!v.engine_available;
    S_MODE = "play"; S_FEN = fen; S_SEL = null; S_HIST = []; S_VIEW = null;
    renderSandbox();
    if (v.game_over) sNote(v.game_over.text);
    else $("sFeedback").innerHTML = `<div class="hintnote">${
      S_ENGINE_OK ? "Make a move for either side — Stockfish grades each one."
        : "⚙ Stockfish isn't installed, so moves are applied but not graded."}</div>`;
  } catch (e) {
    if (req !== S_REQ) return;
    sNote("⚠ " + e.message);
  }
}

// Edit the position on screen. The game stays in the move list until Play is pressed.
function enterSetup() {
  const fen = sViewFen();
  sCancelPending();
  S_MODE = "setup";
  S_MAP = fenPieces(fen);
  $("sSideSel").value = fen.split(" ")[1] === "b" ? "b" : "w";
  S_SEL = null; S_VIEW = null;
  renderSandbox();
  if (S_HIST.length) $("sFeedback").innerHTML = `<div class="hintnote"><b>Play from here</b> starts a new
    game and clears the moves below. To go back to your game instead, click one of its moves.</div>`;
}

// Forget a move that's still being graded; its reply is ignored.
function sCancelPending() {
  S_REQ++;
  S_BUSY = false;
}

async function submitSandboxMove(uci) {
  const req = ++S_REQ;
  const branchAt = S_VIEW;     // playing from an earlier position?
  const before = sViewFen();
  S_BUSY = true;
  renderSHistory(); updateSandboxBar();
  let g = null, problem = "";
  try {
    const r = await fetch(`/api/board/move?fen=${encodeURIComponent(before)}&move=${uci}`);
    g = await r.json();
    if (!r.ok) problem = (g && g.detail) || "Illegal move — try again.";
  } catch (e) {
    problem = "⚠ " + e.message;
  }
  if (req !== S_REQ) return;   // cancelled, or the board has moved on
  S_BUSY = false;
  S_SEL = null;
  if (problem) {
    sNote(problem);
    renderSandbox();
    return;
  }
  // Only now that the move counts do the moves after the earlier position go.
  if (branchAt !== null) S_HIST.length = branchAt + 1;
  S_VIEW = null;
  S_FEN = g.new_fen;
  const whiteMoved = before.split(" ")[1] === "w";
  renderSandboxFeedback(g, whiteMoved);
  pushSHistory(g, before, whiteMoved);
  renderSandbox();
}

function renderSandboxFeedback(g, whiteMoved) {
  if (g.game_over) {
    $("sFeedback").innerHTML = `
      <div class="fbhead"><span class="tag cls-Best">${esc(g.san)}</span></div>
      <div class="fbbody"><b>${esc(g.game_over.text)}</b> Press ↶ Undo to explore another
        continuation, or ✎ Edit board to start again.</div>`;
    return;
  }
  if (!g.graded) {
    $("sFeedback").innerHTML = `<div class="fbbody"><b>${esc(g.san)}</b> played.${
      S_ENGINE_OK ? "" : " Install Stockfish to have moves graded."}</div>`;
    return;
  }
  // eval_after is from the mover's perspective; show it as White's.
  const evW = (whiteMoved ? g.eval_after : -g.eval_after) / 100;
  const line = g.best_line && g.best_line.length
    ? `<div class="fbprinciple"><b>Engine line:</b> ${esc(g.best_line.join(" "))}</div>` : "";
  $("sFeedback").innerHTML = `
    <div class="fbhead"><span class="tag cls-${esc(g.cls)}">${esc(g.cls)}</span> <b>${esc(g.played_san)}</b>
      <span class="fbeval">eval ${evW >= 0 ? "+" : ""}${evW.toFixed(1)} (White)</span></div>
    <div class="fbbody">${esc(g.comment)}</div>${line}`;
}

function pushSHistory(g, before, whiteMoved) {
  const moveNo = parseInt(before.split(" ")[5], 10) || 1;
  S_HIST.push({
    label: `${moveNo}${whiteMoved ? "." : "…"} ${g.san}`,
    cls: g.graded ? g.cls : null,
    fenBefore: before,
    fenAfter: g.new_fen,
    last: { from: g.uci.slice(0, 2), to: g.uci.slice(2, 4) },
    over: !!g.game_over,
    status: g.game_over ? g.game_over.text : g.check ? "Check!" : "",
    feedback: $("sFeedback").innerHTML,
  });
  renderSHistory();
}

function renderSHistory() {
  const box = $("sHistory");
  const shown = S_MODE === "setup" ? -1 : S_VIEW === null ? S_HIST.length - 1 : S_VIEW;
  // Redrawing replaces the buttons, so hand keyboard focus to the new one.
  const focused = document.activeElement && box.contains(document.activeElement)
    ? document.activeElement.dataset.i : null;
  box.innerHTML = S_HIST.map((h, i) =>
    `<button type="button" class="hmv${i === shown ? " on" : ""}${sBrowsing() && i > S_VIEW ? " later" : ""}" data-i="${i}"${
      i === shown ? ' aria-current="true"' : ""}${S_BUSY ? " disabled" : ""}>${
      h.cls ? `<span class="ic cls-${esc(h.cls)}"></span>` : ""}${esc(h.label)}</button>`).join("");
  box.querySelectorAll(".hmv").forEach((el) => el.onclick = () => sShowMove(+el.dataset.i));
  if (focused !== null) sFocusMove(+focused);
}

function sFocusMove(i) {
  const el = $("sHistory").querySelector(`.hmv[data-i="${i}"]`);
  if (el) el.focus({ preventScroll: true });
}

// Show the position after move i. The last move is the current position, where
// play simply continues. Also the way back to the game from setup mode.
function sShowMove(i) {
  if (S_BUSY || !S_HIST[i]) return;
  S_REQ++;                     // drop a "Play from here" check still under way
  S_MODE = "play";
  S_VIEW = i === S_HIST.length - 1 ? null : i;
  S_SEL = null;
  $("sFeedback").innerHTML = S_HIST[i].feedback;
  renderSandbox();
}

function bindSandbox() {
  $("sStart").onclick = () => { S_MAP = fenPieces(START_FEN); $("sSideSel").value = "w"; renderSBoard(); };
  $("sClear").onclick = () => { S_MAP = {}; renderSBoard(); };
  $("sFenLoad").onclick = () => {
    const f = $("sFenIn").value.trim();
    if (!f) return;
    const map = parseFenBoard(f);
    if (!map) { sNote("⚠ That isn't a valid FEN."); return; }
    S_MAP = map;
    const side = f.split(/\s+/)[1];
    if (side === "w" || side === "b") $("sSideSel").value = side;
    renderSBoard();
  };
  $("sPlayBtn").onclick = enterPlay;
  $("sEdit").onclick = enterSetup;
  $("sLive").onclick = () => {
    sShowMove(S_HIST.length - 1);
    sFocusMove(S_HIST.length - 1);   // this button is gone now
  };
  $("sUndo").onclick = () => {
    if (S_BUSY) {
      sCancelPending();
      S_SEL = null;
      renderSandbox();
      $("sFeedback").innerHTML = `<div class="hintnote">Move cancelled. It wasn't played.</div>`;
      return;
    }
    if (sBrowsing()) return;
    const last = S_HIST.pop();
    if (!last) return;
    S_FEN = last.fenBefore;
    S_SEL = null;
    renderSandbox();
    $("sFeedback").innerHTML = `<div class="hintnote">Move undone — it's ${
      S_FEN.split(" ")[1] === "w" ? "White" : "Black"}'s turn again.</div>`;
  };
  $("sFenOut").onclick = () => {
    if (navigator.clipboard) {
      navigator.clipboard.writeText(sViewFen());
      $("sStatus").textContent = "FEN copied";
      setTimeout(() => { if ($("sStatus").textContent === "FEN copied") updateSandboxBar(); }, 1200);
    }
  };
}

initBoardTools();
loadOutsideFiles();

// Allow ?u=username deep links.
const pre = new URLSearchParams(location.search).get("u");
if (pre) { $("username").value = pre; runReport(); }
