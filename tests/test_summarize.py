import json
from pathlib import Path

import pytest

from app.llm import LLMResponse, ToolCall
from app.summarize import TrialSummarizer
from app.trial_facts import extract_facts
from evals.fakes import ScriptedSummaryLLM

FIXTURE = Path(__file__).resolve().parent.parent / "study" / "fixtures" / "synthetic_trials.json"


@pytest.fixture(scope="module")
def facts():
    studies = json.loads(FIXTURE.read_text())["studies"]
    return {f.nct_id: f for f in (extract_facts(s) for s in studies)}


def test_one_shot_returns_unchecked_text(facts):
    result = TrialSummarizer(ScriptedSummaryLLM()).one_shot(facts["NCT98000001"])
    assert result.status == "unchecked"
    assert "UX-101" in result.summary
    assert result.usage["total_tokens"] > 0


def test_verified_accepts_a_correct_first_draft(facts):
    llm = ScriptedSummaryLLM()
    result = TrialSummarizer(llm).verified(facts["NCT98000001"])
    assert result.status == "accepted"
    assert result.attempts == 1 and len(llm.requests) == 1


def test_verified_fixes_an_error_after_feedback(facts):
    llm = ScriptedSummaryLLM(verified_errors={"NCT98000001": "fix_on_retry"})
    result = TrialSummarizer(llm).verified(facts["NCT98000001"])
    assert result.status == "accepted"
    assert result.attempts == 2
    assert "85%" in result.drafts[0] and "85%" not in result.summary
    feedback = [m for m in llm.requests[1] if m["role"] == "tool"]
    assert feedback and "not in the trial record" in feedback[0]["content"]
    assert result.reports[0]["errors"] and not result.reports[1]["errors"]


def test_verified_escalates_a_persistent_error(facts):
    llm = ScriptedSummaryLLM(verified_errors={"NCT98000001": "persistent"})
    result = TrialSummarizer(llm, max_attempts=2).verified(facts["NCT98000001"])
    assert result.status == "needs_review"
    assert result.attempts == 2


class SequenceLLM:
    """Returns the given summaries in order, through the tool call or as JSON text."""

    def __init__(self, summaries, as_text=False):
        self.summaries = list(summaries)
        self.as_text = as_text
        self.requests = []

    def chat(self, messages, tools=None, tool_choice=None):
        self.requests.append(messages)
        args = {"summary": self.summaries[len(self.requests) - 1]}
        if self.as_text:
            return LLMResponse(json.dumps(args), [], {"total_tokens": 10})
        return LLMResponse(None, [ToolCall(f"c{len(self.requests)}", "submit_summary", args)], {"total_tokens": 10})


def test_a_revision_never_replaces_a_correct_draft_with_a_wrong_one(facts):
    short_but_correct = "This study tests UX-101 for prostate cancer. It is a phase 3 study."
    longer_but_wrong = "This study tests UX-101 for prostate cancer. It is a phase 2 study."
    result = TrialSummarizer(SequenceLLM([short_but_correct, longer_but_wrong])).verified(facts["NCT98000001"])
    assert result.summary == short_but_correct
    assert result.status == "accepted_with_warnings"


def test_json_text_fallback_when_the_model_skips_the_tool(facts):
    llm = SequenceLLM(["This study tests UX-101. It is a phase 2 study.", "This study tests UX-101. It is a phase 3 study."],
                      as_text=True)
    result = TrialSummarizer(llm).verified(facts["NCT98000001"])
    assert result.summary.endswith("phase 3 study.")
    assert llm.requests[1][-1]["role"] == "user"  # feedback goes back as a user message
    assert result.usage["total_tokens"] == 20


def test_an_empty_revision_never_replaces_a_draft(facts):
    usable = "This study tests UX-101 for prostate cancer. It is a phase 3 study."
    result = TrialSummarizer(SequenceLLM([usable, ""])).verified(facts["NCT98000001"])
    assert result.summary == usable and result.status == "accepted_with_warnings"


def test_when_every_draft_fails_the_reviewer_gets_the_latest_non_empty_one(facts):
    wrong = "This study tests UX-101 for prostate cancer. It is a phase 2 study."
    result = TrialSummarizer(SequenceLLM([wrong, ""])).verified(facts["NCT98000001"])
    assert result.summary == wrong and result.status == "needs_review"


class OtherKeyLLM(SequenceLLM):
    def chat(self, messages, tools=None, tool_choice=None):
        self.requests.append(messages)
        args = {"text": self.summaries[len(self.requests) - 1]}  # a small model may rename the field
        return LLMResponse(None, [ToolCall(f"c{len(self.requests)}", "submit_summary", args)], {"total_tokens": 10})


def test_summary_is_read_from_a_renamed_field(facts):
    text = "This study tests UX-101 for prostate cancer. It is a phase 3 study."
    result = TrialSummarizer(OtherKeyLLM([text, text])).verified(facts["NCT98000001"])
    assert result.summary == text
