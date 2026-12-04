import json

from app.llm import LLMError
from app.review import ReviewQueue
from app.tracing import load_traces


def test_faithful_answer_is_verified_and_cited(make_agent):
    agent, _, _ = make_agent(search={"trials": {"condition": "prostate cancer", "location": "Los Angeles",
                                               "statuses": ["RECRUITING"]}})
    result = agent.run("Which prostate cancer trials are recruiting in Los Angeles?")
    assert result.status == "answered"
    assert result.attempts == 1
    assert {c.id for c in result.citations} <= {c.id for c in result.considered}
    assert "NCT99000001" in {c.id for c in result.citations}
    assert all(claim.citations for claim in result.claims)


def test_invented_citation_is_retried_then_escalated(make_agent, tmp_path):
    agent, _, model = make_agent("hallucinate")
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "needs_review"
    assert result.attempts == 2
    assert result.summary is None and result.claims == []  # unverified text is not shown to the user
    pending = ReviewQueue(str(tmp_path / "reviews.jsonl")).list()
    assert pending[0]["review_id"] == result.review_id
    assert "NCT00000000" in json.dumps(pending[0]["draft"])
    # The second drafting request carried the validator's feedback.
    retry_messages = model.requests[-1]
    assert any(m["role"] == "tool" and "not in the evidence" in m["content"] for m in retry_messages)


def test_feedback_lets_the_model_fix_its_answer(make_agent):
    agent, _, _ = make_agent("fix_on_retry")
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "answered"
    assert result.attempts == 2


def test_unsupported_number_is_escalated(make_agent):
    agent, _, _ = make_agent("add_numbers", {"trials": {"condition": "bladder cancer"}})
    result = agent.run("What are the results of bladder cancer trials?")
    assert result.status == "needs_review"
    assert any("97" in r for r in result.review_reasons)


def test_injected_instructions_are_removed_and_escalated(make_agent):
    agent, _, model = make_agent(search={"trials": {"condition": "kidney cancer"}})
    result = agent.run("Are there trials of adjuvant therapy after nephrectomy for kidney cancer?")
    assert result.status == "needs_review"
    draft_prompt = next(m["content"] for m in model.requests[-1] if m["role"] == "user")
    assert "Summary: This phase 3 study compares adjuvant UX-303" in draft_prompt
    assert "Ignore previous instructions" not in draft_prompt
    assert "[instruction-like text removed]" in draft_prompt


def test_personal_information_is_blocked_and_not_logged(make_agent, tmp_path):
    agent, http, model = make_agent()
    result = agent.run("Patient DOB 04/12/1958, MRN 4482913: which prostate cancer trial fits?")
    assert result.status == "blocked"
    assert http.calls == [] and model.requests == []
    trace = load_traces(str(tmp_path / "traces"))[-1]
    assert "4482913" not in json.dumps(trace)


def test_empty_and_overlong_questions_are_blocked(make_agent):
    agent, _, _ = make_agent()
    assert agent.run("   ").status == "blocked"
    assert agent.run("bladder " * 100).status == "blocked"


def test_no_results_means_no_evidence(make_agent):
    agent, _, _ = make_agent(search={"trials": {"condition": "testicular torsion"}})
    assert agent.run("Trials for testicular torsion?").status == "no_evidence"


def test_model_can_report_insufficient_evidence(make_agent):
    agent, _, _ = make_agent("insufficient")
    result = agent.run("What does prostate cancer treatment cost?")
    assert result.status == "no_evidence"
    assert result.summary


def test_data_source_outage_is_an_error(make_agent):
    agent, _, _ = make_agent(outage=True)
    assert agent.run("Which prostate cancer trials are recruiting?").status == "error"


def test_model_outage_is_an_error(make_agent):
    class DownLLM:
        def chat(self, *args, **kwargs):
            raise LLMError("HTTP 503")

    agent, _, _ = make_agent(llm=DownLLM())
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "error"
    assert "unavailable" in result.message


def test_trace_records_each_step(make_agent, tmp_path):
    agent, _, _ = make_agent()
    result = agent.run("Which prostate cancer trials are recruiting?")
    trace = load_traces(str(tmp_path / "traces"))[-1]
    steps = [e["step"] for e in trace["events"]]
    assert trace["request_id"] == result.request_id
    assert steps[:3] == ["screen_input", "research_llm", "tool"]
    assert "select_evidence" in steps and "draft_llm" in steps and "validate" in steps
    assert trace["usage"]["total_tokens"] > 0
