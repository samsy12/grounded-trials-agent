from __future__ import annotations

import pytest

from app.agent import Agent
from app.config import Settings
from app.review import ReviewQueue
from app.sources import ClinicalTrialsClient, PubMedClient
from evals.fakes import FixtureHttp, ScriptedLLM


@pytest.fixture
def make_agent(tmp_path):
    """Build an agent wired to the synthetic fixtures and a scripted model."""

    def build(behavior: str = "faithful", search: dict | None = None, outage: bool = False, llm=None):
        http = FixtureHttp(outage=outage)
        settings = Settings(trace_dir=str(tmp_path / "traces"), review_queue_path=str(tmp_path / "reviews.jsonl"))
        model = llm or ScriptedLLM(behavior, search or {"trials": {"condition": "prostate cancer"}})
        agent = Agent(model, ClinicalTrialsClient(http), PubMedClient(http), settings, ReviewQueue(settings.review_queue_path))
        return agent, http, model

    return build
