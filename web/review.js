"use strict";

// The token is kept only in memory for this page view.
let token = "";
const list = document.getElementById("items");

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", "X-Review-Token": token, ...(options.headers || {}) },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

function card(item) {
  const box = el("article", "result");
  box.append(el("p", "badge badge-needs_review", `${item.review_id} · ${item.created_at}`));
  box.append(el("p", "summary", item.question));

  const problems = el("ul", "reasons");
  for (const p of item.problems || []) problems.append(el("li", null, p));
  box.append(el("h2", null, "Problems found"), problems);

  if (item.draft) {
    box.append(el("h2", null, "Draft answer"), el("p", null, item.draft.summary));
    const claims = el("ol", "claims");
    for (const c of item.draft.claims || []) claims.append(el("li", null, `${c.statement} [${c.citations.join(", ")}]`));
    box.append(claims);
  }
  box.append(el("p", "meta", `Evidence shown: ${(item.evidence_ids || []).join(", ")}`));

  const note = el("input", "note");
  note.placeholder = "Reviewer note (optional)";
  const approve = el("button", null, "Approve");
  const reject = el("button", "secondary", "Reject");
  const decide = async (decision) => {
    try {
      await api(`/api/reviews/${encodeURIComponent(item.review_id)}`, {
        method: "POST",
        body: JSON.stringify({ decision, note: note.value }),
      });
      box.replaceChildren(el("p", "message", `${item.review_id} marked ${decision}.`));
    } catch (err) {
      box.append(el("p", "message", err.message));
    }
  };
  approve.addEventListener("click", () => decide("approved"));
  reject.addEventListener("click", () => decide("rejected"));
  const row = el("div", "row");
  row.append(note, approve, reject);
  box.append(row);
  return box;
}

document.getElementById("token-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  token = document.getElementById("token").value;
  list.replaceChildren();
  try {
    const data = await api("/api/reviews");
    if (!data.items.length) list.append(el("p", "message", "Nothing is waiting for review."));
    for (const item of data.items) list.append(card(item));
  } catch (err) {
    list.append(el("p", "message", err.message));
  }
});
