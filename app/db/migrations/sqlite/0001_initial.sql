-- 0001_initial (SQLite)
--
-- Operational data of the agent: every question it handled, the steps it took, the sources
-- it read and cited, the human-review queue, and a daily usage counter.
--
-- ../postgresql/0001_initial.sql creates the same tables with PostgreSQL's native types.
-- SQLite has no timestamp, date, boolean or JSON column types, so here:
--   * tables are STRICT (a value of the wrong type is rejected, as in PostgreSQL);
--   * times are UTC text in one fixed ISO-8601 format, so text order is time order;
--   * CHECK constraints stand in for the missing types.

CREATE TABLE sources (
    source_id     TEXT NOT NULL PRIMARY KEY,   -- 'NCT01234567' or 'PMID:12345678'
    registry      TEXT NOT NULL CHECK (registry IN ('clinicaltrials.gov', 'pubmed')),
    title         TEXT NOT NULL,
    url           TEXT NOT NULL,
    first_seen_at TEXT NOT NULL CHECK (first_seen_at GLOB '????-??-??T??:??:??.???+00:00'),
    last_seen_at  TEXT NOT NULL CHECK (last_seen_at GLOB '????-??-??T??:??:??.???+00:00')
) STRICT;

-- An answer that failed verification and waits for a person. Rows are never updated:
-- the decision is a separate row in review_decisions.
CREATE TABLE reviews (
    review_id    TEXT NOT NULL PRIMARY KEY,
    request_id   TEXT NOT NULL,                -- the run, and the paused workflow thread to resume
    created_at   TEXT NOT NULL CHECK (created_at GLOB '????-??-??T??:??:??.???+00:00'),
    question     TEXT NOT NULL,
    problems     TEXT NOT NULL CHECK (json_valid(problems)),          -- why verification failed (JSON list)
    draft        TEXT CHECK (draft IS NULL OR json_valid(draft)),     -- the unverified draft, for reviewers only
    evidence_ids TEXT NOT NULL CHECK (json_valid(evidence_ids))       -- passages the model was shown (JSON list)
) STRICT;

CREATE INDEX reviews_created_at_idx ON reviews (created_at);

-- One decision per review. The primary key makes the first decision final.
CREATE TABLE review_decisions (
    review_id  TEXT NOT NULL PRIMARY KEY REFERENCES reviews (review_id),
    decision   TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    note       TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 1000),
    decided_at TEXT NOT NULL CHECK (decided_at GLOB '????-??-??T??:??:??.???+00:00')
) STRICT;

-- One row per question.
CREATE TABLE runs (
    request_id        TEXT NOT NULL PRIMARY KEY,
    started_at        TEXT NOT NULL CHECK (started_at GLOB '????-??-??T??:??:??.???+00:00'),
    day               TEXT NOT NULL,           -- UTC day of started_at, for daily rollups
    workflow          TEXT NOT NULL CHECK (workflow IN ('plain', 'langgraph')),
    model             TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL CHECK (status IN ('answered', 'needs_review', 'no_evidence', 'blocked', 'error')),
    question          TEXT,
    attempts          INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    latency_ms        INTEGER NOT NULL CHECK (latency_ms >= 0),
    prompt_tokens     INTEGER NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens INTEGER NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    total_tokens      INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0),
    review_id         TEXT UNIQUE REFERENCES reviews (review_id),
    CONSTRAINT runs_day_matches_start CHECK (day = substr(started_at, 1, 10)),
    -- Privacy rule, enforced here as well as in the code: a question that was refused
    -- (for example because it looked like it contained personal health information)
    -- is counted, but its text is never stored.
    CONSTRAINT runs_blocked_question_not_stored CHECK (status <> 'blocked' OR question IS NULL),
    CONSTRAINT runs_review_only_when_escalated CHECK (review_id IS NULL OR status = 'needs_review')
) STRICT;

CREATE INDEX runs_day_idx ON runs (day);
CREATE INDEX runs_newest_first_idx ON runs (started_at DESC, request_id DESC);

-- The ordered steps of a run: model calls, tool calls and checks.
CREATE TABLE run_events (
    request_id  TEXT NOT NULL REFERENCES runs (request_id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL CHECK (seq >= 1),
    step        TEXT NOT NULL,                 -- research_llm, tool, select_evidence, draft_llm, validate, ...
    name        TEXT,                          -- for a tool step, which tool: search_trials, get_trial, search_pubmed
    duration_ms REAL CHECK (duration_ms IS NULL OR duration_ms >= 0),   -- NULL for steps that are not timed
    failed      INTEGER NOT NULL DEFAULT 0 CHECK (failed IN (0, 1)),    -- an error, or a check that found problems
    detail      TEXT NOT NULL CHECK (json_valid(detail)),               -- the step's other attributes (JSON object)
    PRIMARY KEY (request_id, seq)
) STRICT;

CREATE INDEX run_events_step_idx ON run_events (step);

-- Which sources a run showed to the model, and which of those the answer cited.
CREATE TABLE run_sources (
    request_id TEXT NOT NULL REFERENCES runs (request_id) ON DELETE CASCADE,
    source_id  TEXT NOT NULL REFERENCES sources (source_id),
    cited      INTEGER NOT NULL CHECK (cited IN (0, 1)),
    PRIMARY KEY (request_id, source_id)
) STRICT;

CREATE INDEX run_sources_source_idx ON run_sources (source_id);

-- Questions sent to the model per UTC day; the daily cap is checked against this counter.
CREATE TABLE usage_daily (
    day       TEXT NOT NULL PRIMARY KEY CHECK (day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    questions INTEGER NOT NULL CHECK (questions >= 0)
) STRICT;

-- The review queue as the application reads it: each review with its decision, if any.
CREATE VIEW review_queue AS
SELECT v.review_id,
       v.request_id,
       v.created_at,
       v.question,
       v.problems,
       v.draft,
       v.evidence_ids,
       COALESCE(d.decision, 'pending') AS status,
       d.note AS reviewer_note,
       d.decided_at AS resolved_at
FROM reviews v
LEFT JOIN review_decisions d ON d.review_id = v.review_id;
