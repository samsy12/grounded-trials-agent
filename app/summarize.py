"""Plain-language trial summaries, written two ways.

one_shot   the model rewrites the record in one step (like a single generative-AI pass)
verified   the model gets a key-facts sheet, writes a structured draft, code checks it against the
           record, the model revises once with the problems listed, and anything still factually
           wrong is flagged for human review
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from .llm import ChatModel, LLMResponse, assistant_message, json_from_text
from .summary_checks import CheckReport, check_summary
from .trial_facts import TrialFacts, fact_sheet, source_text

PROMPT_VERSION = "2026-12-01"

ONE_SHOT_PROMPT = """You write plain-language summaries of clinical trials for patients and families.
Rewrite the trial record below so that a reader at an 8th-grade reading level can understand it.
Cover what the study is testing and why, who can join, what taking part involves, the study phase and
recruitment status, and where it takes place. Use only information in the record. Write 150 to 300
words in short sentences. Return only the summary."""

VERIFIED_PROMPT = ONE_SHOT_PROMPT.replace(
    "Return only the summary.",
    "Use the exact values from the key facts for phase, recruitment status, number of participants, "
    "ages, sex and treatment names. Do not add numbers, names or claims that are not in the record. "
    "Call submit_summary with the summary.",
)

SUBMIT_SUMMARY_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_summary",
        "description": "Submit the plain-language summary.",
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string", "description": "150 to 300 words, plain language."}},
            "required": ["summary"],
        },
    },
}
FORCE_SUBMIT = {"type": "function", "function": {"name": "submit_summary"}}


@dataclass
class SummaryResult:
    method: str  # "one_shot" or "verified"
    nct_id: str
    summary: str
    status: str  # one_shot: "unchecked"; verified: "accepted", "accepted_with_warnings" or "needs_review"
    drafts: list[str] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    attempts: int = 1
    usage: dict[str, int] = field(default_factory=dict)
    latency_ms: int = 0


def _add(total: dict[str, int], usage: dict[str, int]) -> None:
    for key, value in usage.items():
        total[key] = total.get(key, 0) + value


def _summary_text(arguments: dict[str, Any] | None, content: str | None) -> str:
    """The summary from a submit_summary call: its "summary" field, else any other text field, else the reply text."""
    arguments = arguments if isinstance(arguments, dict) else {}
    value = arguments.get("summary")
    if not (isinstance(value, str) and value.strip()):
        value = next((v for v in arguments.values() if isinstance(v, str) and v.strip()), None)
    return str(value or content or "").strip()


class TrialSummarizer:
    def __init__(self, llm: ChatModel, max_attempts: int = 2, target_grade: float = 8.0):
        self.llm = llm
        self.max_attempts = max_attempts
        self.target_grade = target_grade

    def one_shot(self, facts: TrialFacts) -> SummaryResult:
        started = time.perf_counter()
        response = self.llm.chat(
            [
                {"role": "system", "content": ONE_SHOT_PROMPT},
                {"role": "user", "content": f"Trial record:\n{source_text(facts)}"},
            ]
        )
        text = (response.content or "").strip()
        return SummaryResult(
            method="one_shot",
            nct_id=facts.nct_id,
            summary=text,
            status="unchecked",
            drafts=[text],
            usage=dict(response.usage),
            latency_ms=round((time.perf_counter() - started) * 1000),
        )

    def verified(self, facts: TrialFacts) -> SummaryResult:
        started = time.perf_counter()
        usage: dict[str, int] = {}
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": VERIFIED_PROMPT},
            {"role": "user", "content": f"Key facts:\n{fact_sheet(facts)}\n\nTrial record:\n{source_text(facts)}"},
        ]
        drafts: list[str] = []
        reports: list[CheckReport] = []
        for attempt in range(1, self.max_attempts + 1):
            response = self.llm.chat(messages, tools=[SUBMIT_SUMMARY_TOOL], tool_choice=FORCE_SUBMIT)
            _add(usage, response.usage)
            call = next((c for c in response.tool_calls if c.name == "submit_summary"), None)
            arguments = call.arguments if call else json_from_text(response.content)
            text = _summary_text(arguments, response.content)
            report = check_summary(text, facts, self.target_grade)
            drafts.append(text)
            reports.append(report)
            if not report.errors and not report.warnings:
                break
            if attempt < self.max_attempts:
                feedback = {
                    "accepted": False,
                    "problems": report.problems(),
                    "instruction": "Revise the summary to fix every problem. Keep it at or below an 8th-grade "
                    "reading level and use only the trial record.",
                }
                if call is not None:
                    messages.append(assistant_message(LLMResponse(content=response.content, tool_calls=[call])))
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(feedback)})
                else:
                    messages.append({"role": "user", "content": json.dumps(feedback)})

        # Keep the latest draft with no factual errors, so a revision aimed at readability can
        # never replace a correct draft with a wrong or empty one. If every draft has an error,
        # keep the latest non-empty one for the human reviewer.
        latest = range(len(drafts) - 1, -1, -1)
        chosen = next((i for i in latest if not reports[i].errors),
                      next((i for i in latest if drafts[i]), len(drafts) - 1))
        final = reports[chosen]
        status = "needs_review" if final.errors else "accepted_with_warnings" if final.warnings else "accepted"
        return SummaryResult(
            method="verified",
            nct_id=facts.nct_id,
            summary=drafts[chosen],
            status=status,
            drafts=drafts,
            reports=[r.to_dict() for r in reports],
            attempts=len(drafts),
            usage=usage,
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
