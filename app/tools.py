"""Tools the model can call, their JSON schemas, and the code that runs them."""

from __future__ import annotations

from typing import Any

import requests
from pydantic import BaseModel, Field, ValidationError

from .guardrails import INJECTION_FLAG, sanitize_evidence_text
from .schemas import EvidenceDoc
from .sources.clinicaltrials import STATUSES, ClinicalTrialsClient, pretty_phase, pretty_status
from .sources.pubmed import PubMedClient

RESEARCH_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_trials",
            "description": "Search ClinicalTrials.gov. Returns trial IDs, titles, status and phase.",
            "parameters": {
                "type": "object",
                "properties": {
                    "condition": {"type": "string", "description": "Disease or condition, e.g. 'bladder cancer'."},
                    "intervention": {"type": "string", "description": "Optional drug, device or procedure."},
                    "location": {"type": "string", "description": "Optional city, state or country."},
                    "statuses": {
                        "type": "array",
                        "items": {"type": "string", "enum": sorted(STATUSES)},
                        "description": "Optional recruitment statuses to keep.",
                    },
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["condition"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trial",
            "description": "Fetch one ClinicalTrials.gov study by its NCT ID.",
            "parameters": {
                "type": "object",
                "properties": {"nct_id": {"type": "string", "pattern": "^NCT\\d{8}$"}},
                "required": ["nct_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_pubmed",
            "description": "Search PubMed for published articles. Returns PMIDs, titles and years.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 8},
                    "min_year": {"type": "integer", "minimum": 1950, "maximum": 2100},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish_research",
            "description": "Call when you have enough evidence, or when more searching will not help.",
            "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": []},
        },
    },
]

SUBMIT_ANSWER_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_answer",
        "description": "Submit the final answer. Every claim must cite the evidence IDs that support it.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "A 2-4 sentence answer based only on the evidence."},
                "claims": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "statement": {"type": "string"},
                            "citations": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        },
                        "required": ["statement", "citations"],
                    },
                },
                "insufficient_evidence": {"type": "boolean"},
            },
            "required": ["summary", "claims", "insufficient_evidence"],
        },
    },
}


class SearchTrialsArgs(BaseModel):
    condition: str = Field(min_length=2, max_length=200)
    intervention: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=200)
    statuses: list[str] | None = None
    max_results: int = Field(default=6, ge=1, le=10)


class GetTrialArgs(BaseModel):
    nct_id: str = Field(pattern=r"^NCT\d{8}$")


class SearchPubMedArgs(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    max_results: int = Field(default=5, ge=1, le=8)
    min_year: int | None = Field(default=None, ge=1950, le=2100)


def _clamp(args: dict[str, Any], key: str, low: int, high: int) -> dict[str, Any]:
    if key in args:
        try:
            args[key] = max(low, min(int(args[key]), high))
        except (TypeError, ValueError):
            args.pop(key)
    return args


def listing(doc: EvidenceDoc) -> dict[str, Any]:
    """The short view of a record the model sees during research."""
    item: dict[str, Any] = {"id": doc.id, "title": doc.title[:200]}
    if doc.source == "clinicaltrials.gov":
        item["status"] = pretty_status(doc.metadata.get("status", ""))
        item["phase"] = ", ".join(pretty_phase(p) for p in doc.metadata.get("phases", [])) or "Not specified"
    else:
        item["year"] = doc.metadata.get("year", "")
    return item


class ToolExecutor:
    """Runs tool calls and keeps every retrieved record as evidence for this request."""

    def __init__(self, trials: ClinicalTrialsClient, pubmed: PubMedClient, max_docs: int = 40):
        self.trials = trials
        self.pubmed = pubmed
        self.max_docs = max_docs
        self.evidence: dict[str, EvidenceDoc] = {}
        self.errors: list[str] = []

    def _keep(self, docs: list[EvidenceDoc]) -> list[EvidenceDoc]:
        kept = []
        for doc in docs:
            if doc.id in self.evidence:
                kept.append(self.evidence[doc.id])
                continue
            if len(self.evidence) >= self.max_docs:
                break
            clean, flagged = sanitize_evidence_text(doc.text)
            flags = doc.flags + ([INJECTION_FLAG] if flagged else [])
            doc = doc.model_copy(update={"text": clean, "flags": flags})
            self.evidence[doc.id] = doc
            kept.append(doc)
        return kept

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        args = dict(arguments or {})
        try:
            if name == "search_trials":
                parsed = SearchTrialsArgs.model_validate(_clamp(args, "max_results", 1, 10))
                docs = self.trials.search(
                    parsed.condition, parsed.intervention, parsed.location, parsed.statuses, parsed.max_results
                )
            elif name == "get_trial":
                parsed_get = GetTrialArgs.model_validate({"nct_id": str(args.get("nct_id", "")).strip().upper()})
                docs = [self.trials.get(parsed_get.nct_id)]
            elif name == "search_pubmed":
                parsed_pm = SearchPubMedArgs.model_validate(_clamp(args, "max_results", 1, 8))
                docs = self.pubmed.search(parsed_pm.query, parsed_pm.max_results, parsed_pm.min_year)
            else:
                return {"error": f"unknown tool: {name}"}
        except ValidationError as exc:
            first = exc.errors()[0]
            field = ".".join(str(part) for part in first.get("loc", ()))
            return {"error": f"invalid arguments for {name}: {field} {first.get('msg', '')}".strip()}
        except (requests.RequestException, ValueError) as exc:
            message = f"{name} failed: {type(exc).__name__}"
            self.errors.append(message)
            return {"error": f"{message}. The data source may be unavailable."}

        kept = self._keep(docs)
        return {"count": len(kept), "results": [listing(d) for d in kept]}
