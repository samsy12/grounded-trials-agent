// The operations dashboard. It reads /api/dashboard (aggregates computed in SQL) and, for
// reviewers, /api/runs. Geometry and formatting live in ./lib and are unit-tested under Node;
// this file only fetches data and builds the page.
//
// Text from users, the model and the data sources is untrusted. Every piece of it is put on
// the page with textContent or as an attribute value, never as HTML.

import { fillDays, rankedBars, roundedTop, stackColumns, tallestColumn, timeline } from "./lib/charts.js";
import {
  MISSING, formatCount, formatDateTime, formatDay, formatDayLong, formatDuration, formatInt, formatPercent, plural,
} from "./lib/format.js";

const SVG_NS = "http://www.w3.org/2000/svg";

// Color follows the series, never its position: these three slots are fixed.
const SERIES = [
  { key: "answered", label: "Verified answer", slot: 1 },
  { key: "needs_review", label: "Sent for human review", slot: 2 },
  { key: "unanswered", label: "No answer (not enough evidence, not processed, or an error)", short: "No answer", slot: 3 },
];
const OUTCOMES = [
  ["answered", "Verified answer"],
  ["needs_review", "Sent for human review"],
  ["no_evidence", "Not enough evidence"],
  ["blocked", "Not processed"],
  ["error", "Error"],
];
const OUTCOME_LABEL = Object.fromEntries(OUTCOMES);
const STEP_LABELS = {
  screen_input: "Screen the question",
  research_llm: "Model: choose searches",
  search_trials: "Search ClinicalTrials.gov",
  get_trial: "Fetch one trial",
  search_pubmed: "Search PubMed",
  select_evidence: "Select passages",
  draft_llm: "Model: draft the answer",
  validate: "Check the draft",
  escalate: "Send for human review",
  human_review: "Human review",
  error: "Error",
};
const TEXTURES = { 2: "tex-45", 3: "tex-135" }; // slot -> pattern id; slot 1 stays solid

const state = { days: 30, patterns: false, data: null, tableView: {}, token: "", runs: [], nextBefore: null };

// --- small helpers ----------------------------------------------------------------------

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function svg(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, String(value));
  return node;
}

function stepLabel(name) {
  return STEP_LABELS[name] || name;
}

function remember(key, value) {
  try {
    localStorage.setItem(key, String(value));
  } catch {
    // Storage can be unavailable (private mode); the setting then lasts for this visit only.
  }
}

function recall(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

// --- tooltip ----------------------------------------------------------------------------
// One tooltip for the page. It repeats what the legend, the labels and the table view
// already say, so nothing can be read only by hovering.

const tooltip = document.getElementById("tooltip");

function showTooltip(title, rows, anchor) {
  tooltip.replaceChildren(el("p", "tooltip-title", title));
  for (const row of rows) {
    const line = el("p", "tooltip-row");
    if (row.slot) line.append(el("span", `tooltip-key key-${row.slot}`));
    line.append(el("strong", null, row.value), el("span", "name", row.label));
    tooltip.append(line);
  }
  tooltip.hidden = false;
  const box = tooltip.getBoundingClientRect();
  const centre = anchor.x !== undefined ? anchor.x : anchor.left + anchor.width / 2;
  const top = anchor.y !== undefined ? anchor.y - 14 : anchor.top - 6;
  const left = Math.min(window.innerWidth - box.width - 8, Math.max(8, centre - box.width / 2));
  const above = top - box.height;
  tooltip.style.left = `${left}px`;
  tooltip.style.top = `${above >= 8 ? above : (anchor.y !== undefined ? anchor.y + 18 : anchor.bottom + 6)}px`;
}

function hideTooltip() {
  tooltip.hidden = true;
}

// --- shared pieces ----------------------------------------------------------------------

function swatch(slot) {
  const box = svg("svg", { width: 12, height: 12, viewBox: "0 0 12 12", "aria-hidden": "true" });
  const rect = svg("rect", { width: 12, height: 12 });
  if (state.patterns && TEXTURES[slot]) rect.setAttribute("fill", `url(#${TEXTURES[slot]})`);
  else rect.setAttribute("class", `seg-${slot}`);
  box.append(rect);
  return box;
}

function legend() {
  const list = el("ul", "legend");
  for (const series of SERIES) {
    const item = el("li");
    item.append(swatch(series.slot), el("span", null, series.label));
    list.append(item);
  }
  return list;
}

function table(headers, rows) {
  const wrap = el("div", "table-wrap");
  const node = el("table", "data-table");
  const head = el("tr");
  for (const header of headers) {
    const th = el("th", header.num ? "num" : null, header.label);
    th.scope = "col";
    head.append(th);
  }
  const thead = el("thead");
  thead.append(head);
  const tbody = el("tbody");
  for (const cells of rows) {
    const tr = el("tr");
    cells.forEach((cell, index) => {
      const td = el("td", [headers[index].num ? "num" : "", headers[index].wide ? "wide-cell" : ""].join(" ").trim() || null);
      if (cell instanceof Node) td.append(cell);
      else td.textContent = cell === null || cell === undefined ? MISSING : String(cell);
      tr.append(td);
    });
    tbody.append(tr);
  }
  node.append(thead, tbody);
  wrap.append(node);
  return wrap;
}

// A chart card: title, what it shows, and a button that swaps the chart for the same numbers as a table.
function chartCard(node, { id, title, subtitle, chart, tableView, hasData }) {
  node.replaceChildren();
  const head = el("div", "card-head");
  const titles = el("div");
  titles.append(el("h2", null, title), el("p", "card-sub", subtitle));
  head.append(titles);
  const body = el("div");
  if (!hasData) {
    body.append(el("p", "empty", "No questions in this period yet."));
    node.append(head, body);
    return;
  }
  const toggle = el("button", "ghost", "Show as table");
  toggle.type = "button";
  const draw = () => {
    const asTable = Boolean(state.tableView[id]);
    toggle.textContent = asTable ? "Show as chart" : "Show as table";
    toggle.setAttribute("aria-pressed", String(asTable));
    body.replaceChildren(asTable ? tableView() : chart());
  };
  toggle.addEventListener("click", () => {
    state.tableView[id] = !state.tableView[id];
    draw();
  });
  head.append(toggle);
  node.append(head, body);
  draw();
}

// --- service line and tiles -------------------------------------------------------------

function renderService(data) {
  const service = data.service;
  const parts = [
    service.mode === "demo" ? "Offline demo: synthetic records and a scripted model" : `Live: ${service.model || "no model configured"}`,
    service.workflow === "langgraph" ? "LangGraph workflow" : "plain workflow",
    service.database === "postgresql" ? "PostgreSQL" : "SQLite",
  ];
  if (service.daily_question_limit > 0) {
    parts.push(`${formatInt(data.questions_today)} of ${formatInt(service.daily_question_limit)} questions used today`);
  }
  document.getElementById("service").textContent = parts.join(" · ");
}

function renderTiles(data) {
  const { summary, reviews } = data;
  const total = summary.requests;
  const count = (status) => summary.by_status[status] || 0;
  const processed = total - count("blocked");
  const tiles = [
    { label: "Questions", value: formatCount(total), sub: `${formatCount(summary.tokens.total_tokens)} tokens in all` },
    { label: "Verified answers", value: formatPercent(count("answered"), total),
      sub: `${formatInt(count("answered"))} of ${formatInt(total)}` },
    { label: "Sent for human review", value: formatPercent(count("needs_review"), total),
      sub: reviews.pending ? `${plural(reviews.pending, "answer")} waiting for a decision`
        : `${formatInt(count("needs_review"))} of ${formatInt(total)}` },
    { label: "Median response time", value: processed ? formatDuration(summary.latency_ms.p50) : MISSING,
      sub: processed ? `95% within ${formatDuration(summary.latency_ms.p95)}` : "No processed questions" },
    { label: "Tokens per question", value: processed ? formatCount(summary.tokens.total_tokens / processed) : MISSING,
      sub: "Prompt and reply, all model calls" },
    { label: "Drafts that failed a check", value: formatCount(summary.failed_validation_checks),
      sub: `${plural(summary.answers_needing_retry, "question")} needed a second draft` },
  ];
  const node = document.getElementById("tiles");
  node.replaceChildren();
  for (const tile of tiles) {
    const box = el("div", "tile");
    box.append(el("p", "tile-label", tile.label), el("p", "tile-value", tile.value), el("p", "tile-sub", tile.sub));
    node.append(box);
  }
}

// --- questions per day (stacked columns) ------------------------------------------------

function dailyRows(data) {
  const rows = data.daily.map((row) => ({ ...row, unanswered: row.no_evidence + row.blocked + row.error }));
  return fillDays(rows, data.range.since, data.range.until, SERIES.map((series) => series.key));
}

function drawDailyChart(holder, days) {
  const width = Math.max(280, Math.floor(holder.clientWidth));
  const box = { width, height: 260, left: 38, right: 10, top: 24, bottom: 30 };
  const chart = stackColumns(days, SERIES.map((series) => series.key), box);
  const slotOf = Object.fromEntries(SERIES.map((series) => [series.key, series.slot]));
  const root = svg("svg", { class: "chart-svg", width, height: box.height, viewBox: `0 0 ${width} ${box.height}`,
                            role: "group", "aria-label": "Questions per day by outcome. Use the arrow keys to move between days." });

  for (const tick of chart.ticks) {
    if (tick.value > 0) {
      root.append(svg("line", { class: "grid-line", x1: chart.plot.x, x2: chart.plot.x + chart.plot.width, y1: tick.y, y2: tick.y }));
    }
    const label = svg("text", { class: "axis-text", x: chart.plot.x - 8, y: tick.y + 4, "text-anchor": "end" });
    label.textContent = formatCount(tick.value);
    root.append(label);
  }

  const groups = [];
  const activate = (index, anchor) => {
    const column = chart.columns[index];
    const day = days[index];
    groups.forEach((group, i) => group.classList.toggle("is-active", i === index));
    showTooltip(formatDayLong(column.day),
      [...SERIES.map((series) => ({ slot: series.slot, value: formatInt(day[series.key]), label: series.short || series.label })),
       { value: formatInt(column.total), label: "in all" }],
      anchor);
  };
  const deactivate = () => {
    groups.forEach((group) => group.classList.remove("is-active", "is-focused"));
    hideTooltip();
  };

  chart.columns.forEach((column, index) => {
    const group = svg("g", { class: "column" });
    group.append(svg("rect", { class: "band-wash", x: column.bandX, y: chart.plot.y, width: column.bandWidth,
                               height: chart.plot.height, rx: 3 }));
    for (const segment of column.segments) {
      const slot = slotOf[segment.key];
      const mark = segment.cap
        ? svg("path", { d: roundedTop(segment.x, segment.y, segment.width, segment.height) })
        : svg("rect", { x: segment.x, y: segment.y, width: segment.width, height: segment.height });
      if (state.patterns && TEXTURES[slot]) mark.setAttribute("fill", `url(#${TEXTURES[slot]})`);
      mark.setAttribute("class", state.patterns && TEXTURES[slot] ? "seg" : `seg seg-${slot}`);
      group.append(mark);
    }
    // The whole band is the hover and focus target, not just the painted bar.
    const day = days[index];
    const hit = svg("rect", { class: "band-hit", x: column.bandX, y: chart.plot.y, width: column.bandWidth,
                              height: chart.plot.height, role: "img", tabindex: index === days.length - 1 ? 0 : -1 });
    hit.setAttribute("aria-label", `${formatDayLong(column.day)}: ${plural(column.total, "question")}. ` +
      SERIES.map((series) => `${series.short || series.label}: ${day[series.key]}`).join(", ") + ".");
    hit.addEventListener("pointermove", (event) => activate(index, { x: event.clientX, y: event.clientY }));
    hit.addEventListener("pointerleave", deactivate);
    hit.addEventListener("focus", () => {
      activate(index, hit.getBoundingClientRect());
      group.classList.add("is-focused");
    });
    hit.addEventListener("blur", deactivate);
    hit.addEventListener("keydown", (event) => {
      const moves = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: days.length - 1 };
      if (!(event.key in moves)) return;
      event.preventDefault();
      const next = Math.min(days.length - 1, Math.max(0, moves[event.key]));
      const target = groups[next].querySelector(".band-hit");
      hit.setAttribute("tabindex", "-1");
      target.setAttribute("tabindex", "0");
      target.focus();
    });
    group.append(hit);
    groups.push(group);
    root.append(group);
  });

  root.append(svg("line", { class: "axis-line", x1: chart.plot.x, x2: chart.plot.x + chart.plot.width,
                            y1: chart.plot.baseline, y2: chart.plot.baseline }));
  for (const index of chart.labels) {
    const column = chart.columns[index];
    const centre = Math.min(width - 24, Math.max(24, column.bandX + column.bandWidth / 2));
    const label = svg("text", { class: "axis-text", x: centre, y: chart.plot.baseline + 18, "text-anchor": "middle" });
    label.textContent = formatDay(column.day);
    root.append(label);
  }
  // One direct label, on the busiest day. The axis, the tooltip and the table carry the rest.
  const tallest = tallestColumn(chart.columns);
  if (tallest >= 0) {
    const column = chart.columns[tallest];
    const label = svg("text", { class: "direct-label", x: column.x + column.width / 2, y: column.top - 6, "text-anchor": "middle" });
    label.textContent = formatCount(column.total);
    root.append(label);
  }
  holder.replaceChildren(root);
}

function renderDaily(data) {
  const days = dailyRows(data);
  const hasData = data.summary.requests > 0;
  chartCard(document.getElementById("daily-card"), {
    id: "daily",
    title: "Questions per day",
    subtitle: `By outcome, ${formatDay(data.range.since)} to ${formatDay(data.range.until)}`,
    hasData,
    chart: () => {
      const wrap = el("div");
      const holder = el("div", "chart");
      wrap.append(legend(), holder);
      // Drawn at the card's real width, and again whenever that width changes.
      let drawn = 0;
      new ResizeObserver(() => {
        const width = Math.floor(holder.clientWidth);
        if (width && width !== drawn) {
          drawn = width;
          hideTooltip();
          drawDailyChart(holder, days);
        }
      }).observe(holder);
      return wrap;
    },
    tableView: () => table(
      [{ label: "Day" }, ...SERIES.map((series) => ({ label: series.short || series.label, num: true })), { label: "Total", num: true }],
      days.filter((day) => SERIES.some((series) => day[series.key] > 0)).reverse().map((day) => [
        formatDayLong(day.day), ...SERIES.map((series) => formatInt(day[series.key])),
        formatInt(SERIES.reduce((sum, series) => sum + day[series.key], 0)),
      ]),
    ),
  });
}

// --- ranked bars (outcomes, time per step) ----------------------------------------------

function barList(bars, describe) {
  const list = el("ul", "hbars");
  for (const bar of bars) {
    const info = describe(bar);
    const item = el("li", "hbar");
    item.tabIndex = 0;
    item.setAttribute("aria-label", info.spoken);
    const track = el("span", "hbar-track");
    const fill = el("span", "hbar-fill");
    // The bar's length is its share of the row, less the room the value needs at its tip.
    fill.style.width = bar.value > 0 ? `max(2px, calc(${bar.share.toFixed(4)} * (100% - 76px)))` : "0";
    track.append(fill, el("span", "hbar-value", info.value));
    item.append(el("span", "hbar-label", info.label), track);
    const show = () => showTooltip(info.label, info.rows, item.getBoundingClientRect());
    item.addEventListener("pointerenter", show);
    item.addEventListener("pointerleave", hideTooltip);
    item.addEventListener("focus", show);
    item.addEventListener("blur", hideTooltip);
    list.append(item);
  }
  return list;
}

function renderOutcomes(data) {
  const total = data.summary.requests;
  const rows = OUTCOMES.map(([key, label]) => ({ key, label, count: data.summary.by_status[key] || 0 }));
  const bars = rankedBars(rows, (row) => row.count);
  chartCard(document.getElementById("outcomes-card"), {
    id: "outcomes",
    title: "How questions ended",
    subtitle: `${plural(total, "question")}, largest group first`,
    hasData: total > 0,
    chart: () => barList(bars, (bar) => ({
      label: bar.row.label,
      value: formatCount(bar.value),
      spoken: `${bar.row.label}: ${plural(bar.value, "question")}, ${formatPercent(bar.value, total)}`,
      rows: [{ value: formatInt(bar.value), label: "questions" }, { value: formatPercent(bar.value, total), label: "of all questions" }],
    })),
    tableView: () => table(
      [{ label: "Outcome" }, { label: "Questions", num: true }, { label: "Share", num: true }],
      bars.map((bar) => [bar.row.label, formatInt(bar.value), formatPercent(bar.value, total)]),
    ),
  });
}

function renderSteps(data) {
  const bars = rankedBars(data.steps, (row) => row.mean_ms);
  chartCard(document.getElementById("steps-card"), {
    id: "steps",
    title: "Time per step",
    subtitle: "Mean duration of one call, slowest first",
    hasData: data.steps.length > 0,
    chart: () => barList(bars, (bar) => ({
      label: stepLabel(bar.row.step),
      value: formatDuration(bar.value),
      spoken: `${stepLabel(bar.row.step)}: mean ${formatDuration(bar.value)} over ${plural(bar.row.calls, "call")}`,
      rows: [
        { value: formatDuration(bar.row.mean_ms), label: "mean" },
        { value: formatDuration(bar.row.p95_ms), label: "95th percentile" },
        { value: formatInt(bar.row.calls), label: bar.row.calls === 1 ? "call" : "calls" },
        { value: formatInt(bar.row.failures), label: "failed" },
      ],
    })),
    tableView: () => table(
      [{ label: "Step" }, { label: "Calls", num: true }, { label: "Failed", num: true }, { label: "Mean", num: true },
       { label: "95th percentile", num: true }, { label: "Total", num: true }],
      bars.map((bar) => [stepLabel(bar.row.step), formatInt(bar.row.calls), formatInt(bar.row.failures),
                         formatDuration(bar.row.mean_ms), formatDuration(bar.row.p95_ms), formatDuration(bar.row.total_ms)]),
    ),
  });
}

// --- sources ----------------------------------------------------------------------------

function sourceLink(source) {
  // Only an https address becomes a link; anything else is shown as plain text.
  if (typeof source.url !== "string" || !source.url.startsWith("https://")) return el("span", null, source.source_id);
  const link = el("a", null, source.source_id);
  link.href = source.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function renderSources(data) {
  const node = document.getElementById("sources-card");
  node.replaceChildren();
  const head = el("div", "card-head");
  const titles = el("div");
  titles.append(el("h2", null, "Most-cited sources"),
                el("p", "card-sub", "Trials and articles that verified answers cited, and how often they were shown to the model"));
  head.append(titles);
  node.append(head);
  if (!data.sources.length) {
    node.append(el("p", "empty", "No verified answer has cited a source in this period yet."));
    return;
  }
  node.append(table(
    [{ label: "Source" }, { label: "Title", wide: true }, { label: "From" }, { label: "Cited", num: true }, { label: "Shown", num: true }],
    data.sources.map((source) => [sourceLink(source), source.title,
                                  source.registry === "pubmed" ? "PubMed" : "ClinicalTrials.gov",
                                  formatInt(source.times_cited), formatInt(source.times_shown)]),
  ));
}

// --- loading the aggregates -------------------------------------------------------------

function render() {
  if (!state.data) return;
  hideTooltip();
  renderService(state.data);
  renderTiles(state.data);
  renderDaily(state.data);
  renderOutcomes(state.data);
  renderSteps(state.data);
  renderSources(state.data);
}

async function load() {
  const content = document.getElementById("content");
  const problem = document.getElementById("load-error");
  content.classList.add("is-loading"); // the previous render stays in place, dimmed, while new data loads
  try {
    const response = await fetch(`/api/dashboard?days=${state.days}`);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
    state.data = data;
    problem.hidden = true;
    render();
  } catch (err) {
    problem.textContent = `The dashboard data could not be loaded: ${err.message}`;
    problem.hidden = false;
  } finally {
    content.classList.remove("is-loading");
  }
}

// --- runs and traces (reviewers) --------------------------------------------------------

async function api(path) {
  const response = await fetch(path, { headers: { "X-Review-Token": state.token } });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

function renderRuns() {
  const node = document.getElementById("runs");
  node.replaceChildren();
  if (!state.runs.length) {
    node.append(el("p", "empty", "No runs match."));
    return;
  }
  node.append(table(
    [{ label: "Started" }, { label: "Outcome" }, { label: "Question", wide: true }, { label: "Drafts", num: true },
     { label: "Time", num: true }, { label: "Tokens", num: true }, { label: "Cited", num: true }],
    state.runs.map((run) => {
      const open = el("button", "link", formatDateTime(run.started_at));
      open.type = "button";
      open.title = "Show the steps of this run";
      open.addEventListener("click", () => openTrace(run.request_id));
      return [open, el("span", "pill", OUTCOME_LABEL[run.status] || run.status),
              run.question === null ? "(not stored: the question was refused)" : run.question,
              formatInt(run.attempts), formatDuration(run.latency_ms), formatCount(run.total_tokens),
              formatInt(run.sources_cited)];
    }),
  ));
  if (state.nextBefore) {
    const more = el("button", "ghost", "Show older runs");
    more.type = "button";
    more.addEventListener("click", () => loadRuns(false));
    node.append(more);
  }
}

async function loadRuns(reset) {
  const node = document.getElementById("runs");
  const status = document.getElementById("status-filter").value;
  const params = new URLSearchParams({ limit: "20" });
  if (status) params.set("status", status);
  if (!reset && state.nextBefore) params.set("before", state.nextBefore.join(","));
  try {
    const page = await api(`/api/runs?${params}`);
    state.runs = reset ? page.items : state.runs.concat(page.items);
    state.nextBefore = page.next_before;
    renderRuns();
  } catch (err) {
    node.replaceChildren(el("p", "message", err.message));
  }
  if (reset) document.getElementById("trace").replaceChildren();
}

function detailText(event) {
  const detail = event.detail || {};
  if (detail.error) return String(detail.error);
  if (Array.isArray(detail.problems)) return detail.problems.length ? detail.problems.join("; ") : "No problems found";
  if (detail.args) return Object.entries(detail.args).map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join(", ");
  if (Array.isArray(detail.tool_calls)) return detail.tool_calls.length ? `Asked for: ${detail.tool_calls.join(", ")}` : "No tool calls";
  if (Array.isArray(detail.shown)) return `${detail.shown.length} of ${detail.candidates} documents kept`;
  if (Array.isArray(detail.phi_found)) return detail.phi_found.length ? `Found: ${detail.phi_found.join(", ")}` : "Nothing personal found";
  if (detail.review_id) return `Reference ${detail.review_id}`;
  if (detail.decision) return `Decision: ${detail.decision}`;
  return "";
}

async function openTrace(requestId) {
  const node = document.getElementById("trace");
  try {
    const run = await api(`/api/runs/${encodeURIComponent(requestId)}`);
    const box = el("div", "trace");
    box.append(el("h3", null, `Run ${run.request_id}`));
    const facts = [OUTCOME_LABEL[run.status] || run.status, formatDateTime(run.started_at),
                   run.workflow === "langgraph" ? "LangGraph workflow" : "plain workflow",
                   run.model || "no model name", formatDuration(run.latency_ms),
                   `${formatInt(run.total_tokens)} tokens`];
    if (run.review_id) facts.push(`review ${run.review_id}: ${run.review_status}`);
    box.append(el("p", "card-sub", facts.join(" · ")));
    box.append(el("p", null, run.question === null ? "(not stored: the question was refused)" : run.question));

    const placed = timeline(run.events);
    box.append(table(
      [{ label: "#", num: true }, { label: "Step" }, { label: "What happened", wide: true }, { label: "Time", num: true }],
      placed.map(({ event, start, length }) => {
        const what = el("div");
        what.append(el("span", "detail-text", detailText(event) + (event.failed ? " (failed)" : "")));
        if (event.duration_ms !== null) {
          // Where this step sits in the run, on one shared time line.
          const bar = el("span", "step-bar");
          const span = el("span");
          span.style.left = `${(start * 100).toFixed(2)}%`;
          span.style.width = `${(length * 100).toFixed(2)}%`;
          bar.append(span);
          what.append(bar);
        }
        return [event.seq, stepLabel(event.name || event.step), what,
                event.duration_ms === null ? MISSING : formatDuration(event.duration_ms)];
      }),
    ));
    if (run.sources.length) {
      box.append(el("h3", null, "Sources shown to the model"));
      box.append(table(
        [{ label: "Source" }, { label: "Title", wide: true }, { label: "In the answer" }],
        run.sources.map((source) => [sourceLink(source), source.title, source.cited ? "Cited" : "Not cited"]),
      ));
    }
    node.replaceChildren(box);
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    node.replaceChildren(el("p", "message", err.message));
  }
}

// --- start ------------------------------------------------------------------------------

function start() {
  const savedDays = Number(recall("dashboard.days"));
  if ([7, 30, 90].includes(savedDays)) state.days = savedDays;
  // Patterns are an accessibility setting: off unless asked for, on in forced-colors mode.
  state.patterns = recall("dashboard.patterns") === "true" || window.matchMedia("(forced-colors: active)").matches;

  // The line patterns, defined once and used by the chart and its legend.
  const defs = svg("svg", { width: 0, height: 0, "aria-hidden": "true", class: "visually-hidden" });
  for (const [slot, id] of Object.entries(TEXTURES)) {
    const pattern = svg("pattern", { id, width: 6, height: 6, patternUnits: "userSpaceOnUse",
                                     patternTransform: `rotate(${id === "tex-45" ? 45 : 135})` });
    pattern.append(svg("rect", { width: 6, height: 6, class: `seg-${slot}` }),
                   svg("line", { x1: 0, y1: 3, x2: 6, y2: 3, class: `tex-ink tex-ink-${slot}` }));
    defs.append(pattern);
  }
  document.querySelector(".viz-root").append(defs);

  for (const input of document.querySelectorAll("#range input")) {
    input.checked = Number(input.value) === state.days;
    input.addEventListener("change", () => {
      state.days = Number(input.value);
      remember("dashboard.days", state.days);
      load();
    });
  }
  const patterns = document.getElementById("patterns");
  patterns.checked = state.patterns;
  patterns.addEventListener("change", () => {
    state.patterns = patterns.checked;
    remember("dashboard.patterns", state.patterns);
    render();
  });

  const filter = document.getElementById("status-filter");
  const all = el("option", null, "All outcomes");
  all.value = "";
  filter.append(all);
  for (const [key, label] of OUTCOMES) {
    const option = el("option", null, label);
    option.value = key;
    filter.append(option);
  }
  filter.addEventListener("change", () => {
    if (state.token) loadRuns(true);
  });
  document.getElementById("token-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.token = document.getElementById("token").value; // kept in memory for this page view only
    loadRuns(true);
  });
  window.addEventListener("scroll", hideTooltip, { passive: true });

  load();
}

start();
