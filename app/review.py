"""A small human-review queue for answers that failed verification.

Stored as JSON lines so every decision leaves an audit trail. Fine for a demo; a real
deployment would use a database with access control.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

Decision = Literal["approved", "rejected"]


class ReviewQueue:
    def __init__(self, path: str):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _write(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(item) + "\n" for item in items), encoding="utf-8")
        tmp.replace(self.path)  # atomic, so a crash cannot leave half a file

    def add(self, item: dict[str, Any]) -> str:
        review_id = "R-" + uuid.uuid4().hex[:8]
        record = {
            "review_id": review_id,
            "status": "pending",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **item,
        }
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
        return review_id

    def list(self, status: str | None = "pending") -> list[dict[str, Any]]:
        with self._lock:
            items = self._read()
        return [i for i in items if status is None or i.get("status") == status]

    def resolve(self, review_id: str, decision: Decision, reviewer_note: str = "") -> dict[str, Any] | None:
        with self._lock:
            items = self._read()
            for item in items:
                if item.get("review_id") == review_id:
                    if item.get("status") != "pending":
                        return item
                    item["status"] = decision
                    item["reviewer_note"] = reviewer_note[:1000]
                    item["resolved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    self._write(items)
                    return item
        return None
