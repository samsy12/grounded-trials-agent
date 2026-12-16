"""The human-review queue for answers that failed verification.

Items and decisions are rows in the SQL database (tables reviews and review_decisions).
Both are insert-only, so the queue is its own audit trail, and the first decision on an
item is final. Access control is a shared reviewer token checked by the API.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .store import Store

Decision = Literal["approved", "rejected"]


class ReviewQueue:
    def __init__(self, store: "Store"):
        self.store = store

    def add(self, item: dict[str, Any]) -> str:
        """Queue an unverified answer for a person. Returns its reference, such as R-1a2b3c4d."""
        return self.store.add_review(item)

    def list(self, status: str | None = "pending") -> list[dict[str, Any]]:
        return self.store.list_reviews(status)

    def resolve(self, review_id: str, decision: Decision, reviewer_note: str = "") -> dict[str, Any] | None:
        return self.store.decide_review(review_id, decision, reviewer_note)
