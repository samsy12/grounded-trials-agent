"""Per-request traces (JSON lines) and simple metrics computed from them."""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_write_lock = threading.Lock()


class Tracer:
    """Records each step of one request: what ran, with which arguments, how long it took."""

    def __init__(self, trace_dir: str | None = None, request_id: str | None = None):
        self.trace_dir = Path(trace_dir) if trace_dir else None
        self.request_id = request_id or uuid.uuid4().hex[:12]
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.events: list[dict[str, Any]] = []
        self.question = ""

    @contextmanager
    def span(self, step: str, **attrs: Any) -> Iterator[dict[str, Any]]:
        event: dict[str, Any] = {"step": step, **attrs}
        start = time.perf_counter()
        try:
            yield event
        except Exception as exc:
            event["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            raise
        finally:
            event["ms"] = round((time.perf_counter() - start) * 1000, 1)
            self.events.append(event)

    def event(self, step: str, **attrs: Any) -> None:
        self.events.append({"step": step, **attrs})

    def finish(self, **fields: Any) -> dict[str, Any]:
        record = {
            "request_id": self.request_id,
            "started_at": self.started_at,
            "question": self.question,
            **fields,
            "events": self.events,
        }
        if self.trace_dir:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            path = self.trace_dir / f"{self.started_at[:10]}.jsonl"
            with _write_lock, path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, default=str) + "\n")
        return record


def load_traces(trace_dir: str | None) -> list[dict[str, Any]]:
    if not trace_dir or not Path(trace_dir).exists():
        return []
    records = []
    for path in sorted(Path(trace_dir).glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return records


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[index]


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Monitoring view: outcomes, validation failures, retries, latency and token use."""
    statuses = Counter(r.get("status", "unknown") for r in records)
    latencies = [float(r.get("latency_ms", 0)) for r in records]
    retries = sum(1 for r in records if int(r.get("attempts", 0) or 0) > 1)
    failed_checks = sum(
        1 for r in records for e in r.get("events", []) if e.get("step") == "validate" and e.get("problems")
    )
    tokens: Counter[str] = Counter()
    for r in records:
        tokens.update({k: v for k, v in (r.get("usage") or {}).items() if isinstance(v, int)})
    total = len(records)
    return {
        "requests": total,
        "by_status": dict(statuses),
        "needs_review_rate": round(statuses.get("needs_review", 0) / total, 3) if total else 0.0,
        "answers_needing_retry": retries,
        "failed_validation_checks": failed_checks,
        "latency_ms": {"p50": _percentile(latencies, 50), "p95": _percentile(latencies, 95)},
        "tokens": dict(tokens),
    }
