import json

from app.llm import LLMError
from app.store import Store


def test_faithful_answer_is_verified_and_cited(make_agent):
    agent, _, _ = make_agent(search={"trials": {"condition": "prostate cancer", "location": "Los Angeles",
                                               "statuses": ["RECRUITING"]}})
    result = agent.run("Which prostate cancer trials are recruiting in Los Angeles?")
    assert result.status == "answered"
    assert result.attempts == 1
    assert {c.id for c in result.citations} <= {c.id for c in result.considered}
    assert "NCT99000001" in {c.id for c in result.citations}
    assert all(claim.citations for claim in result.claims)


def stored(tmp_path):
    """A second connection to the same database file: what a restarted server would find."""
    return Store.open(f"sqlite:///{tmp_path / 'app.db'}")


def test_invented_citation_is_retried_then_escalated(make_agent, tmp_path):
    agent, _, model = make_agent("hallucinate")
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "needs_review"
    assert result.attempts == 2
    assert result.summary is None and result.claims == []  # unverified text is not shown to the user
    pending = stored(tmp_path).list_reviews()
    assert pending[0]["review_id"] == result.review_id and pending[0]["status"] == "pending"
    assert pending[0]["request_id"] == result.request_id
    assert "NCT00000000" in json.dumps(pending[0]["draft"])
    run = stored(tmp_path).get_run(result.request_id)
    assert run["status"] == "needs_review" and run["review_id"] == result.review_id
    assert run["sources"] and not any(s["cited"] for s in run["sources"])  # shown to the model, never cited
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


def test_personal_information_is_blocked_and_not_stored(make_agent, tmp_path):
    agent, http, model = make_agent()
    result = agent.run("Patient DOB 04/12/1958, MRN 4482913: which prostate cancer trial fits?")
    assert result.status == "blocked"
    assert http.calls == [] and model.requests == []
    run = stored(tmp_path).get_run(result.request_id)
    assert run["status"] == "blocked" and run["question"] is None
    assert run["events"][0]["detail"]["phi_found"] == ["medical record number", "date of birth"]
    # Nothing from the question is anywhere in the database file, not only in that one row.
    for suffix in ("", "-wal"):
        path = tmp_path / f"app.db{suffix}"
        if path.exists():
            content = path.read_bytes()
            assert b"4482913" not in content and b"04/12/1958" not in content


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
    run = stored(tmp_path).get_run(result.request_id)
    steps = [e["step"] for e in run["events"]]
    assert run["question"] == "Which prostate cancer trials are recruiting?"
    assert run["workflow"] == "plain" and run["status"] == "answered"
    assert steps[:3] == ["screen_input", "research_llm", "tool"]
    assert "select_evidence" in steps and "draft_llm" in steps and "validate" in steps
    assert [e["seq"] for e in run["events"]] == list(range(1, len(steps) + 1))
    assert run["events"][2]["name"] == "search_trials" and run["events"][2]["duration_ms"] >= 0
    assert run["total_tokens"] > 0 and run["total_tokens"] == result.usage["total_tokens"]
    # The sources table agrees with the answer the user saw.
    assert {s["source_id"] for s in run["sources"] if s["cited"]} == {c.id for c in result.citations}
    assert {s["source_id"] for s in run["sources"]} == {c.id for c in result.considered}


def test_an_answer_is_returned_even_if_the_trace_cannot_be_saved(make_agent, caplog):
    agent, _, _ = make_agent()

    def broken(record):
        raise RuntimeError("database is down: Which prostate cancer trials are recruiting?")

    agent.store.record_run = broken
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "answered"
    assert "could not save the trace" in caplog.text
    assert "prostate" not in caplog.text  # the log names the kind of error, never the question
