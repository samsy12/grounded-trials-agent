"use strict";

// Everything is rendered with textContent, never innerHTML, so text from the
// model or the data sources cannot inject markup into the page.

const EXAMPLES = [
  "Which phase 3 prostate cancer trials are recruiting in Los Angeles?",
  "Are there trials for BCG-unresponsive non-muscle-invasive bladder cancer?",
  "What has been published on PSMA PET for detecting recurrent prostate cancer?",
];

const STATUS_LABELS = {
  answered: "Verified answer",
  needs_review: "Sent for human review",
  no_evidence: "Not enough evidence",
  blocked: "Not processed",
  error: "Error",
};

const form = document.getElementById("ask-form");
const input = document.getElementById("question");
const button = document.getElementById("ask-button");
const output = document.getElementById("result");

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function sourceLink(citation) {
  const link = el("a", "chip", citation.id);
  link.href = citation.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.title = citation.title;
  return link;
}

function render(data) {
  output.replaceChildren();
  output.hidden = false;

  const badge = el("p", `badge badge-${data.status}`, STATUS_LABELS[data.status] || data.status);
  output.append(badge);
  if (data.message) output.append(el("p", "message", data.message));
  if (data.summary) output.append(el("p", "summary", data.summary));

  if (data.claims && data.claims.length) {
    const byId = Object.fromEntries((data.citations || []).map((c) => [c.id, c]));
    const list = el("ol", "claims");
    for (const claim of data.claims) {
      const item = el("li", null);
      item.append(el("span", null, claim.statement + " "));
      for (const id of claim.citations) {
        item.append(byId[id] ? sourceLink(byId[id]) : el("span", "chip", id));
      }
      list.append(item);
    }
    output.append(el("h2", null, "Statements and sources"), list);
  }

  if (data.review_reasons && data.review_reasons.length) {
    const reasons = el("ul", "reasons");
    for (const reason of data.review_reasons) reasons.append(el("li", null, reason));
    output.append(el("h2", null, "Why it was not verified"), reasons);
  }

  if (data.considered && data.considered.length) {
    const details = el("details", "considered");
    details.append(el("summary", null, `Evidence considered (${data.considered.length})`));
    const list = el("ul", null);
    for (const c of data.considered) {
      const item = el("li", null);
      item.append(sourceLink(c), el("span", null, " " + c.title));
      list.append(item);
    }
    details.append(list);
    output.append(details);
  }

  const tokens = data.usage && data.usage.total_tokens ? ` · ${data.usage.total_tokens} tokens` : "";
  output.append(el("p", "meta",
    `Request ${data.request_id} · ${data.latency_ms} ms · ${data.attempts} drafting attempt(s)${tokens}`));
}

function renderError(message) {
  output.replaceChildren(el("p", "badge badge-error", "Error"), el("p", "message", message));
  output.hidden = false;
}

async function ask(question) {
  button.disabled = true;
  button.textContent = "Working…";
  try {
    const response = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
    render(data);
  } catch (err) {
    renderError(err.message);
  } finally {
    button.disabled = false;
    button.textContent = "Ask";
  }
}

for (const text of EXAMPLES) {
  const chip = el("button", "example", text);
  chip.type = "button";
  chip.addEventListener("click", () => { input.value = text; input.focus(); });
  document.getElementById("examples").append(chip);
}

fetch("/api/health")
  .then((response) => response.json())
  .then((health) => {
    const banner = document.getElementById("mode-banner");
    if (health.mode === "demo") {
      banner.textContent = "Offline demo: answers come from synthetic records and a scripted model, not real data.";
      banner.hidden = false;
    } else if (!health.llm_configured) {
      banner.textContent = "No language model is configured yet. Set LLM_MODEL and LLM_API_KEY, then restart.";
      banner.hidden = false;
    }
  })
  .catch(() => {});

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const question = input.value.trim();
  if (question) ask(question);
});
