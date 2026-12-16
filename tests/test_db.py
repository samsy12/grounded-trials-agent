"""The database layer: SQL files, migrations, transactions and the rules the schema enforces.

Tests that take `store` or `database_url` run on SQLite and, when TEST_DATABASE_URL is set,
on PostgreSQL too. Nothing here is mocked: each test talks to a real database.
"""

import re
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from app.db import Database, DatabaseError
from app.db.engine import (
    MIGRATIONS_DIR,
    load_queries,
    parameter_names,
    split_statements,
    strip_comments,
    to_pyformat,
)
from app.store import Store

APP = Path(__file__).resolve().parent.parent / "app"
T0 = "2026-12-01T09:00:00.000+00:00"


def run_row(**changes):
    row = dict(request_id="r1", started_at=T0, day="2026-12-01", workflow="plain", model="m", status="answered",
               question="q", attempts=1, latency_ms=10, prompt_tokens=1, completion_tokens=1, total_tokens=2,
               review_id=None)
    return {**row, **changes}


def count(store, table):
    with store.db.transaction(readonly=True) as tx:
        return tx.execute(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]


# --- reading SQL text ---------------------------------------------------------------------


def test_parameters_and_statement_ends_are_found_only_in_code():
    sql = """-- a comment with :not_a_parameter; and an unmatched ' quote
        SELECT ':x; y' AS a, "odd:name" AS b, t.c::text, :first, :second_2 -- trailing :third
        FROM t WHERE a = :first AND b LIKE '50%' /* block ; :fourth */ ; SELECT 2;"""
    first, second = split_statements(sql)
    assert second == "SELECT 2"
    assert parameter_names(first) == ("first", "second_2")
    assert "--" not in strip_comments(sql) and ":third" not in strip_comments(sql)
    converted = to_pyformat(first)
    assert converted.count("%(first)s") == 2 and "%(second_2)s" in converted
    assert "':x; y'" in converted and "t.c::text" in converted and "'50%%'" in converted


def test_every_query_file_loads_and_every_query_is_used():
    queries = load_queries()
    assert len(queries) >= 15 and all(q.sql and not q.sql.endswith(";") for q in queries.values())
    used = set(re.findall(r'tx\.(?:run|one)\(\s*"([a-z_]+)"', (APP / "store.py").read_text(encoding="utf-8")))
    assert used == set(queries), f"unused: {set(queries) - used}; missing: {used - set(queries)}"


def test_both_dialects_have_the_same_migrations():
    names = {d: sorted(p.name for p in (MIGRATIONS_DIR / d).glob("*.sql")) for d in ("sqlite", "postgresql")}
    assert names["sqlite"] == names["postgresql"] and names["sqlite"]


def test_query_definitions_are_checked_when_loaded(tmp_path):
    (tmp_path / "a.sql").write_text("-- name: two_statements\nSELECT 1; SELECT 2;\n", encoding="utf-8")
    with pytest.raises(DatabaseError, match="exactly one statement"):
        load_queries(tmp_path)
    (tmp_path / "a.sql").write_text("-- name: same\nSELECT 1;\n-- name: same\nSELECT 2;\n", encoding="utf-8")
    with pytest.raises(DatabaseError, match="defined twice"):
        load_queries(tmp_path)


def test_wrong_query_name_or_parameters_fail_before_reaching_the_database(store):
    with store.db.transaction() as tx:
        with pytest.raises(DatabaseError, match="no query named"):
            tx.run("no_such_query")
        with pytest.raises(DatabaseError, match=r"missing \['day'\]"):
            tx.run("get_usage")
        with pytest.raises(DatabaseError, match=r"unexpected \['extra'\]"):
            tx.run("get_usage", day="2026-12-01", extra=1)


def test_unsupported_addresses_are_refused_without_repeating_them():
    for url in ("mysql://user:hunter2@host/db", "sqlite:///", "sqlite:///:memory:", "just-a-path.db"):
        with pytest.raises(DatabaseError) as failure:
            Database(url)
        assert "hunter2" not in str(failure.value)


# --- migrations ---------------------------------------------------------------------------


def test_migrations_apply_once(database_url):
    database = Database(database_url)
    assert database.migrate() == ["0001_initial"]
    assert database.migrate() == []
    assert Database(database_url).applied_migrations() == ["0001_initial"]


def copy_migrations(tmp_path, dialect):
    target = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR / dialect, target / dialect)
    return target


def test_a_later_migration_upgrades_a_database_and_keeps_its_data(database_url, tmp_path):
    first = Database(database_url)
    first.migrate()
    Store(first).record_run({"request_id": "kept", "started_at": T0, "status": "answered", "question": "q",
                             "latency_ms": 1, "events": []})

    migrations = copy_migrations(tmp_path, first.dialect)
    (migrations / first.dialect / "0002_add_note.sql").write_text(
        "ALTER TABLE runs ADD COLUMN note TEXT;\nCREATE INDEX runs_note_idx ON runs (note);\n", encoding="utf-8")
    upgraded = Database(database_url, migrations_dir=migrations)
    assert upgraded.migrate() == ["0002_add_note"]
    assert upgraded.applied_migrations() == ["0001_initial", "0002_add_note"]
    with upgraded.transaction() as tx:
        assert tx.execute("SELECT request_id, note FROM runs") == [{"request_id": "kept", "note": None}]


def test_a_failed_migration_changes_nothing(database_url, tmp_path):
    dialect = Database(database_url).dialect
    migrations = copy_migrations(tmp_path, dialect)
    broken = migrations / dialect / "0002_broken.sql"
    broken.write_text("CREATE TABLE half_done (id INTEGER PRIMARY KEY);\nCREATE TABLE no_columns_here;\n",
                      encoding="utf-8")
    database = Database(database_url, migrations_dir=migrations)
    with pytest.raises(Exception):
        database.migrate()
    # The whole batch is one transaction, so nothing of it exists: not the half-made table,
    # and not the tables of the migration that ran before the broken one.
    for table in ("half_done", "runs", "schema_migrations"):
        with pytest.raises(Exception):
            with database.transaction() as tx:
                tx.execute(f"SELECT COUNT(*) FROM {table}")

    broken.unlink()
    assert database.migrate() == ["0001_initial"]


# --- transactions -------------------------------------------------------------------------


def test_a_transaction_that_fails_leaves_nothing_behind(store):
    with pytest.raises(RuntimeError):
        with store.db.transaction() as tx:
            tx.run("insert_run", **run_row())
            raise RuntimeError("something went wrong before the commit")
    assert count(store, "runs") == 0


def test_a_run_is_saved_completely_or_not_at_all(store):
    record = {"request_id": "r1", "started_at": T0, "status": "answered", "question": "q", "latency_ms": 5,
              "considered": [{"id": "NCT00000001", "title": "t", "url": "u", "source": "clinicaltrials.gov"}],
              "cited": ["NCT00000001"],
              "events": [{"step": "draft_llm", "ms": 3.0}, {"step": "validate", "ms": -1.0}]}  # a negative duration
    with pytest.raises(Exception):
        store.record_run(record)
    assert [count(store, t) for t in ("runs", "run_events", "run_sources", "sources")] == [0, 0, 0, 0]


# --- rules the schema enforces ------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    dict(status="blocked", question="Patient MRN 4482913"),  # refused text must not be stored
    dict(status="finished"),                                 # not one of the five outcomes
    dict(latency_ms=-1),
    dict(total_tokens=-5),
    dict(workflow="other"),
    dict(day="2026-12-02"),                                  # not the day of started_at
    dict(review_id="R-missing"),                             # no such review
    dict(request_id=None),
])
def test_runs_that_break_a_rule_are_rejected(store, bad):
    with pytest.raises(Exception):
        with store.db.transaction() as tx:
            tx.run("insert_run", **run_row(**bad))
    assert count(store, "runs") == 0


def test_a_blocked_run_is_accepted_without_its_question(store):
    with store.db.transaction() as tx:
        tx.run("insert_run", **run_row(status="blocked", question=None))
    assert count(store, "runs") == 1


def test_a_review_can_be_linked_only_to_an_escalated_run(store):
    review_id = store.add_review({"request_id": "r1", "question": "q", "problems": ["p"], "evidence_ids": []})
    with pytest.raises(Exception):
        with store.db.transaction() as tx:
            tx.run("insert_run", **run_row(status="answered", review_id=review_id))
    with store.db.transaction() as tx:
        tx.run("insert_run", **run_row(status="needs_review", review_id=review_id))
    with pytest.raises(Exception):  # one run per review
        with store.db.transaction() as tx:
            tx.run("insert_run", **run_row(request_id="r2", status="needs_review", review_id=review_id))


def test_steps_and_source_links_need_their_run_and_are_deleted_with_it(store):
    event = dict(request_id="r1", seq=1, step="draft_llm", name=None, duration_ms=1.5, failed=False, detail="{}")
    with pytest.raises(Exception):  # no run r1 yet
        with store.db.transaction() as tx:
            tx.run("insert_run_event", **event)
    with store.db.transaction() as tx:
        tx.run("insert_run", **run_row())
        tx.run("insert_run_event", **event)
        tx.run("upsert_source", source_id="PMID:1", registry="pubmed", title="t", url="u", seen_at=T0)
        tx.run("insert_run_source", request_id="r1", source_id="PMID:1", cited=True)
    with pytest.raises(Exception):  # the same step number twice
        with store.db.transaction() as tx:
            tx.run("insert_run_event", **event)
    with pytest.raises(Exception):  # a registry that does not exist
        with store.db.transaction() as tx:
            tx.run("upsert_source", source_id="X:1", registry="wikipedia", title="t", url="u", seen_at=T0)
    with pytest.raises(Exception):  # a source that is still linked cannot be removed
        with store.db.transaction() as tx:
            tx.execute("DELETE FROM sources")

    with store.db.transaction() as tx:
        tx.execute("DELETE FROM runs WHERE request_id = :request_id", {"request_id": "r1"})
    assert [count(store, t) for t in ("run_events", "run_sources", "sources")] == [0, 0, 1]


def test_a_decision_needs_its_review_and_cannot_be_replaced(store):
    decision = dict(review_id="R-none", decision="approved", note="", decided_at=T0)
    with pytest.raises(Exception):  # no such review
        with store.db.transaction() as tx:
            tx.run("decide_review", **decision)
    review_id = store.add_review({"request_id": "r1", "question": "q", "problems": [], "evidence_ids": []})
    with pytest.raises(Exception):  # not a decision
        with store.db.transaction() as tx:
            tx.run("decide_review", **{**decision, "review_id": review_id, "decision": "maybe"})
    with store.db.transaction() as tx:
        assert tx.run("decide_review", **{**decision, "review_id": review_id}) == [{"review_id": review_id}]
        assert tx.run("decide_review", **{**decision, "review_id": review_id, "decision": "rejected"}) == []
    assert store.list_reviews(status=None)[0]["status"] == "approved"


def test_sqlite_tables_reject_values_of_the_wrong_type(tmp_path):
    """SQLite normally stores any value in any column. STRICT tables make it behave like PostgreSQL."""
    store = Store.open(f"sqlite:///{tmp_path / 'strict.db'}")
    with pytest.raises(sqlite3.IntegrityError):
        with store.db.transaction() as tx:
            tx.run("insert_run", **run_row(latency_ms="soon"))
    with pytest.raises(sqlite3.IntegrityError):
        with store.db.transaction() as tx:
            tx.run("insert_run", **run_row(started_at="2026-12-01 09:00"))  # not the one timestamp format
    with pytest.raises(sqlite3.IntegrityError):
        with store.db.transaction() as tx:
            tx.run("insert_review", review_id="R-1", request_id="r", created_at=T0, question="q",
                   problems="not json", draft=None, evidence_ids="[]")


# --- the daily cap ------------------------------------------------------------------------


def test_daily_cap_counts_per_day_and_zero_means_no_cap(store):
    assert [store.reserve_question(2, "2026-12-01") for _ in range(4)] == [True, True, False, False]
    assert store.reserve_question(2, "2026-12-02") is True
    assert (store.questions_on("2026-12-01"), store.questions_on("2026-12-02"), store.questions_on("2026-12-03")) == (2, 1, 0)
    assert all(store.reserve_question(0, "2026-12-01") for _ in range(5))
    assert store.questions_on("2026-12-01") == 2  # without a cap nothing is counted


def test_daily_cap_holds_when_requests_arrive_together(store):
    granted = []
    start = threading.Barrier(16)

    def ask():
        start.wait()
        granted.append(store.reserve_question(5, "2026-12-01"))

    threads = [threading.Thread(target=ask) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(granted) == [False] * 11 + [True] * 5
    assert store.questions_on("2026-12-01") == 5
