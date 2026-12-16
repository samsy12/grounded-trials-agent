from __future__ import annotations

import os
from pathlib import Path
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


# --- failures on GitHub Actions ---------------------------------------------------------


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


def pytest_terminal_summary(terminalreporter):
    """On GitHub Actions, list every failing test in the run's Annotations box.

    GitHub shows a job's full log only to signed-in users, but annotations appear on the run's
    summary page, so the name of a failing test and its error can be read from there.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    root = Path(terminalreporter.config.rootpath).resolve()
    reports = terminalreporter.stats.get("failed", []) + terminalreporter.stats.get("error", [])
    for report in reports:
        location = getattr(report, "location", None) or (report.nodeid.split("::")[0], None, "")
        file, line = location[0], (location[1] or 0) + 1
        crash = getattr(getattr(report, "longrepr", None), "reprcrash", None)
        if crash is not None:
            message = crash.message
            crashed_in = Path(str(crash.path)).resolve()
            if crashed_in.is_relative_to(root):  # point at the failing line when it is in this repository
                file, line = crashed_in.relative_to(root).as_posix(), crash.lineno
        else:
            lines = str(getattr(report, "longrepr", "") or "failed").strip().splitlines()
            message = lines[-1] if lines else "failed"
        terminalreporter.write_line(
            f"::error file={_escape_property(file)},line={line},title={_escape_property(report.nodeid)}"
            f"::{_escape_data(message[:2000])}"
        )
