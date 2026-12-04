"""Tests for the LangGraph workflow. Skipped when LangGraph is not installed."""

from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from app.config import Settings  # noqa: E402
from app.graph import GraphAgent  # noqa: E402
from app.review import ReviewQueue  # noqa: E402
from app.sources import ClinicalTrialsClient, PubMedClient  # noqa: E402
from app.tracing import load_traces  # noqa: E402
from evals.fakes import FixtureHttp, ScriptedLLM  # noqa: E402
from evals.run_evals import run  # noqa: E402

CASES = Path(__file__).resolve().parent.parent / "evals" / "cases.yaml"


@pytest.fixture
def make_graph_agent(tmp_path):
    def build(behavior="faithful", search=None):
        http = FixtureHttp()
        settings = Settings(trace_dir=str(tmp_path / "traces"), review_queue_path=str(tmp_path / "reviews.jsonl"),
                            workflow="langgraph")
        llm = ScriptedLLM(behavior, search or {"trials": {"condition": "prostate cancer"}})
        return GraphAgent(llm, ClinicalTrialsClient(http), PubMedClient(http), settings,
                          ReviewQueue(settings.review_queue_path)), llm

    return build


def test_graph_passes_the_same_cases_as_the_plain_workflow(tmp_path):
    metrics, passed = run("replay", CASES, tmp_path / "report.md", workflow="langgraph")
    assert passed, metrics


def test_graph_pauses_for_review_and_resumes_with_the_decision(make_graph_agent, tmp_path):
    agent, _ = make_graph_agent("hallucinate")
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "needs_review"
    assert agent.pending_review(result.request_id)
    assert ReviewQueue(str(tmp_path / "reviews.jsonl")).list()[0]["review_id"] == result.review_id

    decision = agent.resume(result.request_id, "rejected", "citation was invented")
    assert decision == {"decision": "rejected", "note": "citation was invented"}
    assert not agent.pending_review(result.request_id)
    # Resuming re-runs only the paused step, so the review queue still has one item.
    assert len(ReviewQueue(str(tmp_path / "reviews.jsonl")).list(status=None)) == 1


def test_resume_without_a_paused_run_returns_none(make_graph_agent):
    agent, _ = make_graph_agent()
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "answered"
    assert agent.resume(result.request_id, "approved") is None


def test_personal_information_never_enters_graph_state(make_graph_agent):
    agent, llm = make_graph_agent()
    result = agent.run("Patient MRN 4482913, DOB 04/12/1958: which prostate cancer trial fits?")
    assert result.status == "blocked"
    assert llm.requests == []
    assert agent.graph.get_state({"configurable": {"thread_id": result.request_id}}).values in ({}, None)


def test_graph_trace_records_nodes_and_tokens(make_graph_agent, tmp_path):
    agent, _ = make_graph_agent("fix_on_retry")
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "answered" and result.attempts == 2
    trace = load_traces(str(tmp_path / "traces"))[-1]
    steps = [e["step"] for e in trace["events"]]
    assert trace["workflow"] == "langgraph"
    assert steps.count("draft_llm") == 2 and steps.count("validate") == 2
    assert trace["usage"]["total_tokens"] > 0
