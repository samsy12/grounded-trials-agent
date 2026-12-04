"""Data models shared by the agent, the API and the evaluations."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

NCT_RE = re.compile(r"NCT\d{8}")
PMID_RE = re.compile(r"PMID:\d{1,9}")

Status = Literal["answered", "needs_review", "no_evidence", "blocked", "error"]


class EvidenceDoc(BaseModel):
    """A normalized record from ClinicalTrials.gov or PubMed."""

    id: str  # "NCT01234567" or "PMID:12345678"
    source: Literal["clinicaltrials.gov", "pubmed"]
    title: str
    url: str
    text: str  # normalized text used for retrieval and grounding checks
    metadata: dict = Field(default_factory=dict)
    flags: list[str] = Field(default_factory=list)


class Claim(BaseModel):
    statement: str = Field(min_length=3, max_length=600)
    citations: list[str] = Field(min_length=1, max_length=5)


class DraftAnswer(BaseModel):
    """What the model must return through the submit_answer tool."""

    summary: str = Field(min_length=1, max_length=1500)
    claims: list[Claim] = Field(default_factory=list, max_length=12)
    insufficient_evidence: bool = False


class Citation(BaseModel):
    id: str
    title: str
    url: str
    source: str


class AgentResult(BaseModel):
    request_id: str
    status: Status
    question: str
    summary: str | None = None
    claims: list[Claim] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    considered: list[Citation] = Field(default_factory=list)  # evidence shown to the model
    message: str | None = None
    review_reasons: list[str] = Field(default_factory=list)
    review_id: str | None = None
    attempts: int = 0
    latency_ms: int = 0
    usage: dict = Field(default_factory=dict)


def normalize_citation(raw: object) -> str:
    """Map loose citation spellings to canonical IDs, e.g. 'pmid 123' -> 'PMID:123'."""
    text = str(raw).strip().strip("[]()").strip()
    compact = text.upper().replace(" ", "")
    if compact.startswith("NCT"):
        return compact
    if compact.startswith("PMID"):
        digits = re.sub(r"\D", "", compact)
        return f"PMID:{digits}" if digits else compact
    if text.isdigit():
        return f"PMID:{text}"
    return text
