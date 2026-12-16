"""What the application stores, as operations on the database.

Runs (one per question), their steps and sources, the human-review queue, the daily usage
counter, and the monitoring queries. The SQL itself is in app/db/queries/*.sql; each method
here runs a few of those named queries inside one transaction.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from typing import Any

from .db import Database
from .db.engine import iso, utc_now

ALL_TIME = "1970-01-01"
FIRST_PAGE = ("9999-12-31T23:59:59.999+00:00", "")  # later than any run: the newest page
STATUSES = ("answered", "needs_review", "no_evidence", "blocked", "error")


def today_utc() -> date:
    return utc_now().date()


def _json(value: Any) -> Any:
    """JSON columns come back as text from SQLite and already parsed from PostgreSQL."""
    return json.loads(value) if isinstance(value, str) else value


def _dump(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False, sort_keys=True)


def _number(value: Any, digits: int = 1) -> float | None:
    return None if value is None else round(float(value), digits)


class Store:
    def __init__(self, database: Database):
        self.db = database

    @classmethod
    def open(cls, url: str) -> "Store":
        """Connect, bring the schema up to date, and return a store ready for use."""
        database = Database(url)
        database.migrate()
        return cls(database)

    @property
    def dialect(self) -> str:
        return self.db.dialect

    # --- runs -------------------------------------------------------------------------

    def record_run(self, record: dict[str, Any]) -> None:
        """Save one finished run with its steps and sources. All of it or none of it is saved."""
        request_id = record["request_id"]
        started_at = record["started_at"]
        status = record["status"]
        usage = record.get("usage") or {}
        cited = set(record.get("cited") or [])
        sources = {s["id"]: s for s in record.get("considered") or []}  # one row per source

        with self.db.transaction() as tx:
            for source in sources.values():
                tx.run("upsert_source", source_id=source["id"], registry=source["source"],
                       title=source["title"], url=source["url"], seen_at=started_at)
            tx.run(
                "insert_run",
                request_id=request_id,
                started_at=started_at,
                day=started_at[:10],
                workflow=record.get("workflow") or "plain",
                model=record.get("model") or "",
                status=status,
                # A refused question is counted but its text is never stored. The table has a
                # CHECK constraint for the same rule, so a mistake here cannot store it either.
                question=None if status == "blocked" else (record.get("question") or ""),
                attempts=int(record.get("attempts") or 0),
                latency_ms=int(record.get("latency_ms") or 0),
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                total_tokens=int(usage.get("total_tokens") or 0),
                review_id=record.get("review_id"),
            )
            for seq, event in enumerate(record.get("events") or [], start=1):
                detail = {k: v for k, v in event.items() if k not in ("step", "name", "ms")}
                step = str(event.get("step") or "unknown")
                tx.run(
                    "insert_run_event",
                    request_id=request_id,
                    seq=seq,
                    step=step,
                    name=str(event["name"]) if step == "tool" and event.get("name") else None,
                    duration_ms=float(event["ms"]) if event.get("ms") is not None else None,
                    failed=bool(event.get("error")) or (step == "validate" and bool(event.get("problems"))),
                    detail=_dump(detail),
                )
            for source_id in sources:
                tx.run("insert_run_source", request_id=request_id, source_id=source_id, cited=source_id in cited)

    def get_run(self, request_id: str) -> dict[str, Any] | None:
        """One run with its ordered steps and its sources, or None."""
        with self.db.transaction(readonly=True) as tx:
            run = tx.one("get_run", request_id=request_id)
            if run is None:
                return None
            events = tx.run("list_run_events", request_id=request_id)
            sources = tx.run("list_run_sources", request_id=request_id)
        run["events"] = [{**e, "failed": bool(e["failed"]), "detail": _json(e["detail"])} for e in events]
        run["sources"] = [{**s, "cited": bool(s["cited"])} for s in sources]
        return run

    def list_runs(self, limit: int = 25, status: str | None = None,
                  before: tuple[str, str] | None = None) -> dict[str, Any]:
        """A page of runs, newest first. Pass the returned next_before to get the page after it."""
        started_at, request_id = before or FIRST_PAGE
        with self.db.transaction(readonly=True) as tx:
            rows = tx.run("list_runs", before_started_at=started_at, before_request_id=request_id,
                          status=status, page_size=limit + 1)  # one extra row tells whether more exist
        items = rows[:limit]
        more = len(rows) > limit
        return {"items": items, "next_before": [items[-1]["started_at"], items[-1]["request_id"]] if more else None}

    def purge_runs_before(self, day: str) -> None:
        """Retention: delete runs older than a UTC day (escalated runs are kept with their review)."""
        with self.db.transaction() as tx:
            tx.run("delete_runs_before", before_day=day)

    # --- human review -----------------------------------------------------------------

    @staticmethod
    def _review(row: dict[str, Any]) -> dict[str, Any]:
        return {**row, "problems": _json(row["problems"]), "draft": _json(row["draft"]),
                "evidence_ids": _json(row["evidence_ids"])}

    def add_review(self, item: dict[str, Any]) -> str:
        review_id = "R-" + uuid.uuid4().hex[:8]
        draft = item.get("draft")
        with self.db.transaction() as tx:
            tx.run(
                "insert_review",
                review_id=review_id,
                request_id=str(item.get("request_id") or ""),
                created_at=iso(utc_now()),
                question=str(item.get("question") or ""),
                problems=_dump(list(item.get("problems") or [])),
                draft=_dump(draft) if draft is not None else None,
                evidence_ids=_dump(list(item.get("evidence_ids") or [])),
            )
        return review_id

    def list_reviews(self, status: str | None = "pending") -> list[dict[str, Any]]:
        with self.db.transaction(readonly=True) as tx:
            return [self._review(row) for row in tx.run("list_reviews", status=status)]

    def decide_review(self, review_id: str, decision: str, note: str = "") -> dict[str, Any] | None:
        """Record a reviewer's decision. Returns the item, or None if there is no such review.

        The first decision is final: deciding again returns the item as it already stands.
        """
        with self.db.transaction() as tx:
            if tx.one("get_review", review_id=review_id) is None:
                return None
            tx.run("decide_review", review_id=review_id, decision=decision, note=note[:1000],
                   decided_at=iso(utc_now()))
            row = tx.one("get_review", review_id=review_id)
        return self._review(row) if row else None

    # --- daily cap --------------------------------------------------------------------

    def reserve_question(self, daily_limit: int, day: str | None = None) -> bool:
        """Count one question against today's cap. False means the cap is reached. 0 = no cap."""
        if daily_limit <= 0:
            return True
        with self.db.transaction() as tx:
            return tx.one("reserve_question", day=day or today_utc().isoformat(), daily_limit=daily_limit) is not None

    def questions_on(self, day: str | None = None) -> int:
        with self.db.transaction(readonly=True) as tx:
            row = tx.one("get_usage", day=day or today_utc().isoformat())
        return int(row["questions"]) if row else 0

    # --- monitoring -------------------------------------------------------------------

    @staticmethod
    def _summary(row: dict[str, Any]) -> dict[str, Any]:
        total = int(row["requests"])
        return {
            "requests": total,
            "by_status": {s: int(row[s]) for s in STATUSES if row[s]},
            "needs_review_rate": round(int(row["needs_review"]) / total, 3) if total else 0.0,
            "answers_needing_retry": int(row["answers_needing_retry"]),
            "failed_validation_checks": int(row["failed_validation_checks"]),
            "latency_ms": {"p50": int(row["p50_ms"] or 0), "p95": int(row["p95_ms"] or 0)},
            "tokens": {k: int(row[k]) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
        }

    def summary(self, since: str = ALL_TIME) -> dict[str, Any]:
        """Outcomes, retries, failed checks, response-time percentiles and token use."""
        with self.db.transaction(readonly=True) as tx:
            row = tx.one("metrics_summary", since=since)
        assert row is not None  # an aggregate without GROUP BY always returns one row
        return self._summary(row)

    def dashboard(self, days: int = 30, today: date | None = None, top_n: int = 10) -> dict[str, Any]:
        """Everything the dashboard shows for the last `days` UTC days, read in one snapshot."""
        today = today or today_utc()
        since = (today - timedelta(days=days - 1)).isoformat()
        with self.db.transaction(readonly=True) as tx:
            summary = tx.one("metrics_summary", since=since)
            daily = tx.run("metrics_daily", since=since)
            steps = tx.run("metrics_steps", since=since)
            sources = tx.run("metrics_sources", since=since, top_n=top_n)
            reviews = tx.one("metrics_reviews", since=since)
            usage = tx.one("get_usage", day=today.isoformat())
        assert summary is not None and reviews is not None
        return {
            "range": {"days": days, "since": since, "until": today.isoformat()},
            "summary": self._summary(summary),
            "daily": [{k: (v if k == "day" else int(v)) for k, v in row.items()} for row in daily],
            "steps": [
                {"step": r["step"], "calls": int(r["calls"]), "failures": int(r["failures"]),
                 "mean_ms": _number(r["mean_ms"]), "p95_ms": _number(r["p95_ms"]), "total_ms": _number(r["total_ms"])}
                for r in steps
            ],
            "sources": [{**r, "times_cited": int(r["times_cited"]), "times_shown": int(r["times_shown"])}
                        for r in sources],
            "reviews": {k: int(v) for k, v in reviews.items()},
            "questions_today": int(usage["questions"]) if usage else 0,
        }
