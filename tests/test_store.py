"""What the application stores and the monitoring numbers computed from it in SQL.

Every test here runs on SQLite and, when TEST_DATABASE_URL is set, on PostgreSQL as well,
so the same query text is checked on both.
"""

import itertools
import math
import random
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.db.engine import iso
from app.server import build_demo_agent
from app.store import STATUSES

TODAY = date(2026, 12, 15)
STEPS = ("research_llm", "search_trials", "get_trial", "search_pubmed", "draft_llm")
SOURCES = [{"id": f"NCT9900{i:04d}", "title": f"Trial {i}", "url": f"https://example.org/t/{i}",
            "source": "clinicaltrials.gov"} for i in range(12)] + \
          [{"id": f"PMID:{7000 + i}", "title": f"Article {i}", "url": f"https://example.org/a/{i}",
            "source": "pubmed"} for i in range(8)]


def make_runs(store, n=160, seed=7):
    """Record n varied runs over the last 45 days and return them as plain dictionaries."""
    rng = random.Random(seed)
    runs = []
    for i in range(n):
        started = datetime(2026, 12, 15, 12, tzinfo=timezone.utc) - timedelta(days=rng.randint(0, 44),
                                                                             seconds=rng.randint(0, 40_000))
        status = rng.choices(STATUSES, weights=(55, 15, 12, 10, 8))[0]
        events = [{"step": "screen_input", "phi_found": ["phone number"] if status == "blocked" else []}]
        considered, cited, review_id = [], [], None
        if status != "blocked":
            for _ in range(rng.randint(1, 5)):
                step = rng.choice(STEPS)
                event = {"step": "tool", "name": step} if step not in ("research_llm", "draft_llm") else {"step": step}
                event["ms"] = round(rng.uniform(1, 3000), 1)
                if rng.random() < 0.1:
                    event["error"] = "TimeoutError: slow"
                events.append(event)
            for attempt in range(1, rng.randint(1, 2) + 1):
                events.append({"step": "validate", "attempt": attempt,
                               "problems": ["claim 1 cites NCT00000000"] if rng.random() < 0.3 else []})
            considered = rng.sample(SOURCES, rng.randint(0, 6))
            if status == "answered" and considered:
                cited = [s["id"] for s in rng.sample(considered, rng.randint(1, len(considered)))]
            if status == "needs_review":
                review_id = store.add_review({"request_id": f"run{i:04d}", "question": f"Question {i}?",
                                              "problems": ["not supported"], "evidence_ids": [s["id"] for s in considered]})
                if rng.random() < 0.6:
                    store.decide_review(review_id, rng.choice(["approved", "rejected"]), "checked")
        tokens = rng.randint(0, 9000) if status != "blocked" else 0
        run = {"request_id": f"run{i:04d}", "started_at": iso(started), "question": f"Question {i}?",
               "status": status, "workflow": rng.choice(["plain", "langgraph"]), "model": "test-model",
               "latency_ms": rng.randint(0, 20) if status == "blocked" else rng.randint(200, 60_000),
               "attempts": 0 if status == "blocked" else rng.randint(1, 2),
               "usage": {"prompt_tokens": tokens // 2, "completion_tokens": tokens - tokens // 2, "total_tokens": tokens},
               "review_id": review_id, "considered": considered, "cited": cited, "events": events}
        store.record_run(run)
        runs.append(run)
    return runs


@pytest.fixture
def ticking_clock(monkeypatch):
    """Every time the store reads the clock it is one second later than the last time.

    Stored times have millisecond resolution, and rows created within the same millisecond
    are ordered by their random IDs. A test about time order therefore sets the clock.
    """
    seconds = itertools.count()
    start = datetime(2026, 12, 15, 9, tzinfo=timezone.utc)
    monkeypatch.setattr("app.store.utc_now", lambda: start + timedelta(seconds=next(seconds)))


def nearest_rank(values, percent):
    """The textbook definition, written independently of the SQL: position ceil(p * n / 100), from 1."""
    ordered = sorted(values)
    return ordered[math.ceil(percent * len(ordered) / 100) - 1] if ordered else 0


def test_summary_matches_an_independent_calculation(store):
    runs = make_runs(store)
    by_status = Counter(r["status"] for r in runs)
    latencies = [r["latency_ms"] for r in runs if r["status"] != "blocked"]
    summary = store.summary()
    assert summary["requests"] == len(runs)
    assert summary["by_status"] == dict(by_status)
    assert summary["needs_review_rate"] == round(by_status["needs_review"] / len(runs), 3)
    assert summary["answers_needing_retry"] == sum(r["attempts"] > 1 for r in runs)
    assert summary["failed_validation_checks"] == sum(
        1 for r in runs for e in r["events"] if e["step"] == "validate" and e["problems"])
    assert summary["latency_ms"] == {"p50": nearest_rank(latencies, 50), "p95": nearest_rank(latencies, 95)}
    assert summary["tokens"] == {key: sum(r["usage"][key] for r in runs)
                                 for key in ("prompt_tokens", "completion_tokens", "total_tokens")}


@pytest.mark.parametrize("days", [1, 7, 30, 90])
def test_dashboard_matches_an_independent_calculation(store, days):
    since = (TODAY - timedelta(days=days - 1)).isoformat()
    runs = [r for r in make_runs(store) if r["started_at"][:10] >= since]
    data = store.dashboard(days, today=TODAY, top_n=5)
    assert data["range"] == {"days": days, "since": since, "until": TODAY.isoformat()}
    assert data["summary"]["requests"] == len(runs)
    assert data["summary"]["by_status"] == dict(Counter(r["status"] for r in runs))

    # Per day, with the running total.
    per_day = defaultdict(list)
    for r in runs:
        per_day[r["started_at"][:10]].append(r)
    expected, running = [], 0
    for day in sorted(per_day):
        counts = Counter(r["status"] for r in per_day[day])
        running += len(per_day[day])
        expected.append({"day": day, "requests": len(per_day[day]), **{s: counts[s] for s in STATUSES},
                         "total_tokens": sum(r["usage"]["total_tokens"] for r in per_day[day]),
                         "running_requests": running})
    assert data["daily"] == expected

    # Per step: calls, failures, mean and 95th percentile, slowest total first.
    durations, failures = defaultdict(list), Counter()
    for r in runs:
        for e in r["events"]:
            if "ms" in e:
                name = e.get("name") or e["step"]
                durations[name].append(e["ms"])
                failures[name] += bool(e.get("error"))
    assert {s["step"] for s in data["steps"]} == set(durations)
    assert [s["total_ms"] for s in data["steps"]] == sorted((s["total_ms"] for s in data["steps"]), reverse=True)
    for step in data["steps"]:
        values = durations[step["step"]]
        assert step["calls"] == len(values) and step["failures"] == failures[step["step"]]
        assert step["mean_ms"] == pytest.approx(sum(values) / len(values), abs=0.06)
        assert step["p95_ms"] == nearest_rank(values, 95)
        assert step["total_ms"] == pytest.approx(sum(values), abs=0.06)

    # Sources: most cited first, ties broken by how often they were shown, then by ID.
    shown, cited = Counter(), Counter()
    for r in runs:
        shown.update(s["id"] for s in r["considered"])
        cited.update(r["cited"])
    ranking = sorted(cited, key=lambda i: (-cited[i], -shown[i], i))[:5]
    assert [(s["source_id"], s["times_cited"], s["times_shown"]) for s in data["sources"]] == \
           [(i, cited[i], shown[i]) for i in ranking]

    # Reviews of the runs in range, by where they stand now.
    states = Counter(q["status"] for q in store.list_reviews(status=None)
                     if q["request_id"] in {r["request_id"] for r in runs})
    assert data["reviews"] == {"escalated": sum(states.values()), "pending": states["pending"],
                               "approved": states["approved"], "rejected": states["rejected"]}


def test_an_empty_database_reports_zeros(store):
    assert store.summary() == {
        "requests": 0, "by_status": {}, "needs_review_rate": 0.0, "answers_needing_retry": 0,
        "failed_validation_checks": 0, "latency_ms": {"p50": 0, "p95": 0},
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    data = store.dashboard(30, today=TODAY)
    assert (data["daily"], data["steps"], data["sources"]) == ([], [], [])
    assert data["reviews"] == {"escalated": 0, "pending": 0, "approved": 0, "rejected": 0}
    assert store.list_runs() == {"items": [], "next_before": None}


def test_a_run_reads_back_as_it_was_recorded(store):
    review_id = store.add_review({"request_id": "r1", "question": "Any trials?", "problems": ["p"], "evidence_ids": []})
    store.record_run({
        "request_id": "r1", "started_at": "2026-12-15T08:30:00.250+00:00", "question": "Any trials? «ünïcödé» 'quoted'",
        "status": "needs_review", "workflow": "langgraph", "model": "m-1", "latency_ms": 4321, "attempts": 2,
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}, "review_id": review_id,
        "considered": [SOURCES[0], SOURCES[13], SOURCES[0]], "cited": [],
        "events": [{"step": "tool", "name": "search_trials", "args": {"condition": "x; DROP TABLE runs"}, "ms": 12.5},
                   {"step": "validate", "attempt": 1, "problems": ["100% wrong"]}],
    })
    run = store.get_run("r1")
    assert run["started_at"] == "2026-12-15T08:30:00.250+00:00"
    assert run["question"] == "Any trials? «ünïcödé» 'quoted'"
    assert (run["status"], run["workflow"], run["model"], run["latency_ms"], run["attempts"]) == \
           ("needs_review", "langgraph", "m-1", 4321, 2)
    assert (run["prompt_tokens"], run["completion_tokens"], run["total_tokens"]) == (100, 20, 120)
    assert (run["review_id"], run["review_status"], run["resolved_at"]) == (review_id, "pending", None)
    assert run["events"] == [
        {"seq": 1, "step": "tool", "name": "search_trials", "duration_ms": 12.5, "failed": False,
         "detail": {"args": {"condition": "x; DROP TABLE runs"}}},
        {"seq": 2, "step": "validate", "name": None, "duration_ms": None, "failed": True,
         "detail": {"attempt": 1, "problems": ["100% wrong"]}},
    ]
    assert [(s["source_id"], s["registry"], s["cited"]) for s in run["sources"]] == \
           [("NCT99000000", "clinicaltrials.gov", False), ("PMID:7001", "pubmed", False)]
    assert store.get_run("missing") is None

    store.decide_review(review_id, "rejected", "wrong trial")
    run = store.get_run("r1")
    assert (run["review_status"], run["reviewer_note"]) == ("rejected", "wrong trial") and run["resolved_at"]


def test_pages_neither_skip_nor_repeat_runs_while_new_ones_arrive(store):
    base = {"status": "answered", "question": "q", "latency_ms": 1, "events": []}
    same_moment = "2026-12-10T10:00:00.000+00:00"
    for i in range(7):  # four of them share one timestamp, so the ID has to break the tie
        started = same_moment if i < 4 else f"2026-12-1{i}T10:00:00.000+00:00"
        store.record_run({**base, "request_id": f"old{i}", "started_at": started})
    first = store.list_runs(limit=3)
    assert [r["request_id"] for r in first["items"]] == ["old6", "old5", "old4"]

    for i in range(3):  # arrive after the first page was read
        store.record_run({**base, "request_id": f"new{i}", "started_at": f"2026-12-2{i}T10:00:00.000+00:00"})
    second = store.list_runs(limit=3, before=tuple(first["next_before"]))
    third = store.list_runs(limit=3, before=tuple(second["next_before"]))
    assert [r["request_id"] for r in second["items"]] == ["old3", "old2", "old1"]
    assert [r["request_id"] for r in third["items"]] == ["old0"] and third["next_before"] is None
    assert [r["request_id"] for r in store.list_runs(limit=2)["items"]] == ["new2", "new1"]


def test_runs_can_be_listed_by_outcome_with_their_cited_source_count(store):
    runs = make_runs(store, n=40, seed=3)
    answered = store.list_runs(limit=100, status="answered")["items"]
    assert {r["request_id"] for r in answered} == {r["request_id"] for r in runs if r["status"] == "answered"}
    cited = {r["request_id"]: len(r["cited"]) for r in runs}
    assert all(r["sources_cited"] == cited[r["request_id"]] for r in answered)
    assert [r["started_at"] for r in answered] == sorted((r["started_at"] for r in answered), reverse=True)
    blocked = store.list_runs(limit=100, status="blocked")["items"]
    assert blocked and all(r["question"] is None for r in blocked)


def test_a_source_is_stored_once_and_refreshed_when_seen_again(store):
    base = {"status": "answered", "question": "q", "latency_ms": 1, "events": []}
    source = {"id": "NCT12345678", "title": "First title", "url": "https://example.org/1", "source": "clinicaltrials.gov"}
    store.record_run({**base, "request_id": "a", "started_at": "2026-12-01T00:00:00.000+00:00", "considered": [source]})
    store.record_run({**base, "request_id": "b", "started_at": "2026-12-05T00:00:00.000+00:00",
                      "considered": [{**source, "title": "Updated title"}], "cited": ["NCT12345678"]})
    with store.db.transaction(readonly=True) as tx:
        rows = tx.execute("SELECT source_id, title, first_seen_at, last_seen_at FROM sources")
    assert rows == [{"source_id": "NCT12345678", "title": "Updated title",
                     "first_seen_at": "2026-12-01T00:00:00.000+00:00", "last_seen_at": "2026-12-05T00:00:00.000+00:00"}]
    top = store.dashboard(30, today=date(2026, 12, 5))["sources"]
    assert [(s["title"], s["times_cited"], s["times_shown"]) for s in top] == [("Updated title", 1, 2)]


def test_review_queue_keeps_what_it_is_given_and_the_first_decision(store, ticking_clock):
    draft = {"summary": "Résumé with \"quotes\" and a backslash \\ and 50%", "claims": [{"statement": "s", "citations": ["NCT1"]}],
             "insufficient_evidence": False}
    first = store.add_review({"request_id": "t-1", "question": "First?", "problems": ["a", "b"], "draft": draft,
                              "evidence_ids": ["NCT1", "PMID:2"]})
    second = store.add_review({"request_id": "t-2", "question": "Second?", "problems": [], "draft": None})
    pending = store.list_reviews()
    assert [p["review_id"] for p in pending] == [first, second]  # oldest first
    assert pending[0]["created_at"] == "2026-12-15T09:00:00.000+00:00"
    assert pending[0]["draft"] == draft and pending[0]["problems"] == ["a", "b"]
    assert pending[0]["evidence_ids"] == ["NCT1", "PMID:2"] and pending[0]["status"] == "pending"
    assert pending[1]["draft"] is None and pending[1]["evidence_ids"] == []

    decided = store.decide_review(first, "approved", "n" * 1500)
    assert decided["status"] == "approved" and len(decided["reviewer_note"]) == 1000 and decided["resolved_at"]
    again = store.decide_review(first, "rejected", "changed my mind")
    assert (again["status"], again["resolved_at"]) == ("approved", decided["resolved_at"])
    assert store.decide_review("R-unknown", "approved") is None
    assert [p["review_id"] for p in store.list_reviews()] == [second]
    assert [p["review_id"] for p in store.list_reviews("approved")] == [first]
    assert len(store.list_reviews(status=None)) == 2


def test_retention_deletes_old_runs_but_keeps_the_review_trail(store):
    base = {"question": "q", "latency_ms": 1, "events": [{"step": "draft_llm", "ms": 2.0}], "considered": [SOURCES[0]]}
    review_id = store.add_review({"request_id": "old-escalated", "question": "q", "problems": ["p"]})
    store.record_run({**base, "request_id": "old", "status": "answered", "started_at": "2026-01-01T00:00:00.000+00:00"})
    store.record_run({**base, "request_id": "old-escalated", "status": "needs_review", "review_id": review_id,
                      "started_at": "2026-01-01T00:00:00.000+00:00"})
    store.record_run({**base, "request_id": "recent", "status": "answered", "started_at": "2026-12-01T00:00:00.000+00:00"})
    store.purge_runs_before("2026-06-01")
    assert store.get_run("old") is None
    assert store.get_run("old-escalated")["review_id"] == review_id and store.get_run("recent") is not None
    with store.db.transaction(readonly=True) as tx:
        assert tx.execute("SELECT COUNT(*) AS n FROM run_events")[0]["n"] == 2


def test_the_agent_writes_its_runs_to_this_database(store, database_url):
    """End to end: the real workflow on synthetic data, stored and read back through SQL."""
    agent = build_demo_agent(Settings(database_url=database_url, demo_mode=True), store)
    answered = agent.run("Which prostate cancer trials are recruiting?")
    escalated = agent.run("Are there trials of adjuvant therapy after nephrectomy for kidney cancer?")
    refused = agent.run("Patient MRN 4482913, DOB 04/12/1958: which trial fits?")
    assert (answered.status, escalated.status, refused.status) == ("answered", "needs_review", "blocked")

    run = store.get_run(answered.request_id)
    assert run["model"] == "scripted (offline demo)" and run["total_tokens"] == answered.usage["total_tokens"]
    assert {s["source_id"] for s in run["sources"] if s["cited"]} == {c.id for c in answered.citations}
    assert store.get_run(escalated.request_id)["review_id"] == escalated.review_id
    assert store.list_reviews()[0]["request_id"] == escalated.request_id
    assert store.get_run(refused.request_id)["question"] is None
    assert store.summary()["by_status"] == {"answered": 1, "needs_review": 1, "blocked": 1}
    listed = store.list_runs()["items"]
    assert {r["request_id"] for r in listed} == {answered.request_id, escalated.request_id, refused.request_id}
    order = [(r["started_at"], r["request_id"]) for r in listed]
    assert order == sorted(order, reverse=True)  # newest first; the ID breaks a tie within a millisecond
