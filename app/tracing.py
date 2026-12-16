"""Per-request traces: what ran, with which arguments, how long it took, and how it ended.

A finished trace is saved to the SQL database as one run with its steps and sources
(see app/store.py). The monitoring numbers are computed from those tables in SQL.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from .db.engine import iso, utc_now

if TYPE_CHECKING:
    from .store import Store

logger = logging.getLogger(__name__)


class Tracer:
    """Records each step of one request and saves the run when it finishes."""

    def __init__(self, store: "Store | None" = None, request_id: str | None = None):
        self.store = store
        self.request_id = request_id or uuid.uuid4().hex[:12]
        self.started_at = iso(utc_now())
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
        if self.store is not None:
            try:
                self.store.record_run(record)
            except Exception as exc:
                # The person asking still gets their answer if the trace cannot be saved. Only the
                # kind of error is logged: a database message can repeat the values it refused.
                logger.error("could not save the trace of request %s (%s)", self.request_id, type(exc).__name__)
        return record
