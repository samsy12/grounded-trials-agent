"""Tests for the LangGraph workflow. Skipped when LangGraph is not installed."""

from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from app.config import Settings  # noqa: E402
from app.graph import GraphAgent  # noqa: E402
from app.sources import ClinicalTrialsClient, PubMedClient  # noqa: E402
from app.store import Store  # noqa: E402
from evals.fakes import FixtureHttp, ScriptedLLM  # noqa: E402
from evals.run_evals import run  # noqa: E402

CASES = Path(__file__).resolve().parent.parent / "evals" / "cases.yaml"


@pytest.fixture
def make_graph_agent(tmp_path):
    def build(behavior="faithful", search=None):
        http = FixtureHttp()
        settings = Settings(database_url=f"sqlite:///{tmp_path / 'app.db'}", workflow="langgraph")
        llm = ScriptedLLM(behavior, search or {"trials": {"condition": "prostate cancer"}})
        return GraphAgent(llm, ClinicalTrialsClient(http), PubMedClient(http), settings,
                          Store.open(settings.database_url)), llm

    return build


def test_graph_passes_the_same_cases_as_the_plain_workflow(tmp_path):
    metrics, passed = run("replay", CASES, tmp_path / "report.md", workflow="langgraph")
    assert passed, metrics


def test_graph_pauses_for_review_and_resumes_with_the_decision(make_graph_agent, tmp_path):
    agent, _ = make_graph_agent("hallucinate")
    result = agent.run("Which prostate cancer trials are recruiting?")
    assert result.status == "needs_review"
    assert agent.pending_review(result.request_id)
    store = Store.open(f"sqlite:///{tmp_path / 'app.db'}")
    assert store.list_reviews()[0]["review_id"] == result.review_id
    assert store.get_run(result.request_id)["review_status"] == "pending"

    decision = agent.resume(result.request_id, "rejected", "citation was invented")
    assert decision == {"decision": "rejected", "note": "citation was invented"}
    assert not agent.pending_review(result.request_id)
    # Resuming re-runs only the paused step, so the review queue still has one item.
    assert len(store.list_reviews(status=None)) == 1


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
    run = Store.open(f"sqlite:///{tmp_path / 'app.db'}").get_run(result.request_id)
    steps = [e["step"] for e in run["events"]]
    assert run["workflow"] == "langgraph" and run["attempts"] == 2
    assert steps.count("draft_llm") == 2 and steps.count("validate") == 2
    assert [e["failed"] for e in run["events"] if e["step"] == "validate"] == [True, False]
    assert run["total_tokens"] > 0
