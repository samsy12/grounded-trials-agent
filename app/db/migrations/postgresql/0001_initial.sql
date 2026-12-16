-- 0001_initial (PostgreSQL)
--
-- Operational data of the agent: every question it handled, the steps it took, the sources
-- it read and cited, the human-review queue, and a daily usage counter.
--
-- ../sqlite/0001_initial.sql creates the same tables for SQLite. The queries in
-- app/db/queries are written once and run unchanged on both.

CREATE TABLE sources (
    source_id     TEXT PRIMARY KEY,            -- 'NCT01234567' or 'PMID:12345678'
    registry      TEXT NOT NULL CHECK (registry IN ('clinicaltrials.gov', 'pubmed')),
    title         TEXT NOT NULL,
    url           TEXT NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL,
    last_seen_at  TIMESTAMPTZ NOT NULL
);

-- An answer that failed verification and waits for a person. Rows are never updated:
-- the decision is a separate row in review_decisions.
CREATE TABLE reviews (
    review_id    TEXT PRIMARY KEY,
    request_id   TEXT NOT NULL,                -- the run, and the paused workflow thread to resume
    created_at   TIMESTAMPTZ NOT NULL,
    question     TEXT NOT NULL,
    problems     JSONB NOT NULL,               -- why verification failed (list)
    draft        JSONB,                        -- the unverified draft, for reviewers only
    evidence_ids JSONB NOT NULL                -- passages the model was shown (list)
);

CREATE INDEX reviews_created_at_idx ON reviews (created_at);

-- One decision per review. The primary key makes the first decision final.
CREATE TABLE review_decisions (
    review_id  TEXT PRIMARY KEY REFERENCES reviews (review_id),
    decision   TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    note       TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 1000),
    decided_at TIMESTAMPTZ NOT NULL
);

-- One row per question.
CREATE TABLE runs (
    request_id        TEXT PRIMARY KEY,
    started_at        TIMESTAMPTZ NOT NULL,
    day               DATE NOT NULL,           -- UTC day of started_at, for daily rollups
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
    CONSTRAINT runs_day_matches_start CHECK (day = CAST(started_at AT TIME ZONE 'UTC' AS DATE)),
    -- Privacy rule, enforced here as well as in the code: a question that was refused
    -- (for example because it looked like it contained personal health information)
    -- is counted, but its text is never stored.
    CONSTRAINT runs_blocked_question_not_stored CHECK (status <> 'blocked' OR question IS NULL),
    CONSTRAINT runs_review_only_when_escalated CHECK (review_id IS NULL OR status = 'needs_review')
);

CREATE INDEX runs_day_idx ON runs (day);
CREATE INDEX runs_newest_first_idx ON runs (started_at DESC, request_id DESC);

-- The ordered steps of a run: model calls, tool calls and checks.
CREATE TABLE run_events (
    request_id  TEXT NOT NULL REFERENCES runs (request_id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL CHECK (seq >= 1),
    step        TEXT NOT NULL,                 -- research_llm, tool, select_evidence, draft_llm, validate, ...
    name        TEXT,                          -- for a tool step, which tool: search_trials, get_trial, search_pubmed
    duration_ms DOUBLE PRECISION CHECK (duration_ms >= 0),   -- NULL for steps that are not timed
    failed      BOOLEAN NOT NULL DEFAULT FALSE,              -- an error, or a check that found problems
    detail      JSONB NOT NULL,                              -- the step's other attributes (object)
    PRIMARY KEY (request_id, seq)
);

CREATE INDEX run_events_step_idx ON run_events (step);

-- Which sources a run showed to the model, and which of those the answer cited.
CREATE TABLE run_sources (
    request_id TEXT NOT NULL REFERENCES runs (request_id) ON DELETE CASCADE,
    source_id  TEXT NOT NULL REFERENCES sources (source_id),
    cited      BOOLEAN NOT NULL,
    PRIMARY KEY (request_id, source_id)
);

CREATE INDEX run_sources_source_idx ON run_sources (source_id);

-- Questions sent to the model per UTC day; the daily cap is checked against this counter.
CREATE TABLE usage_daily (
    day       DATE PRIMARY KEY,
    questions INTEGER NOT NULL CHECK (questions >= 0)
);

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

COMMENT ON TABLE runs IS 'One row per question the agent handled.';
COMMENT ON COLUMN runs.question IS 'NULL when the question was refused; refused text is never stored.';
COMMENT ON TABLE run_events IS 'Ordered steps of a run: model calls, tool calls and checks.';
COMMENT ON TABLE run_sources IS 'Sources shown to the model in a run, and whether the answer cited them.';
COMMENT ON TABLE reviews IS 'Answers that failed verification and wait for a person. Insert-only.';
COMMENT ON TABLE review_decisions IS 'One final decision per review. Insert-only.';
COMMENT ON TABLE usage_daily IS 'Questions sent to the model per UTC day, for the daily cap.';
