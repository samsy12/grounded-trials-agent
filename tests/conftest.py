from __future__ import annotations

import os
from urllib.parse import urlsplit

import pytest

from app.agent import Agent
from app.config import Settings
from app.db import Database
from app.sources import ClinicalTrialsClient, PubMedClient
from app.store import Store
from evals.fakes import FixtureHttp, ScriptedLLM

# The database tests always run on SQLite. Set TEST_DATABASE_URL to a PostgreSQL database
# whose name ends in _test and the same tests run on PostgreSQL as well (CI does this).
POSTGRES_URL = os.environ.get("TEST_DATABASE_URL")
BACKENDS = ["sqlite"] + (["postgresql"] if POSTGRES_URL else [])


@pytest.fixture(params=BACKENDS)
def database_url(request, tmp_path):
    """The address of a fresh, empty database."""
    if request.param == "sqlite":
        return f"sqlite:///{tmp_path / 'test.db'}"
    assert POSTGRES_URL is not None
    if not urlsplit(POSTGRES_URL).path.endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must name a database ending in _test: these tests erase it.")
    with Database(POSTGRES_URL).transaction() as tx:
        tx.script("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public")
    return POSTGRES_URL


@pytest.fixture
def store(database_url):
    return Store.open(database_url)


@pytest.fixture
def make_agent(tmp_path):
    """Build an agent wired to the synthetic fixtures and a scripted model."""

    def build(behavior: str = "faithful", search: dict | None = None, outage: bool = False, llm=None):
        http = FixtureHttp(outage=outage)
        settings = Settings(database_url=f"sqlite:///{tmp_path / 'app.db'}")
        model = llm or ScriptedLLM(behavior, search or {"trials": {"condition": "prostate cancer"}})
        agent = Agent(model, ClinicalTrialsClient(http), PubMedClient(http), settings, Store.open(settings.database_url))
        return agent, http, model

    return build
