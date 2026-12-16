-- Writing and reading runs (one run = one question). Parameters are written :name.
-- Every query here runs unchanged on SQLite and PostgreSQL.

-- name: upsert_source
-- A source is stored once; seeing it again only refreshes its title, link and last-seen time.
INSERT INTO sources (source_id, registry, title, url, first_seen_at, last_seen_at)
VALUES (:source_id, :registry, :title, :url, :seen_at, :seen_at)
ON CONFLICT (source_id) DO UPDATE
SET title = excluded.title,
    url = excluded.url,
    last_seen_at = excluded.last_seen_at;

-- name: insert_run
INSERT INTO runs (request_id, started_at, day, workflow, model, status, question, attempts, latency_ms,
                  prompt_tokens, completion_tokens, total_tokens, review_id)
VALUES (:request_id, :started_at, :day, :workflow, :model, :status, :question, :attempts, :latency_ms,
        :prompt_tokens, :completion_tokens, :total_tokens, :review_id);

-- name: insert_run_event
INSERT INTO run_events (request_id, seq, step, name, duration_ms, failed, detail)
VALUES (:request_id, :seq, :step, :name, :duration_ms, :failed, :detail);

-- name: insert_run_source
INSERT INTO run_sources (request_id, source_id, cited)
VALUES (:request_id, :source_id, :cited);

-- name: get_run
-- One run with the reviewer's decision, if it was escalated and has been decided.
SELECT r.request_id, r.started_at, r.workflow, r.model, r.status, r.question, r.attempts, r.latency_ms,
       r.prompt_tokens, r.completion_tokens, r.total_tokens, r.review_id,
       q.status AS review_status, q.reviewer_note, q.resolved_at
FROM runs r
LEFT JOIN review_queue q ON q.review_id = r.review_id
WHERE r.request_id = :request_id;

-- name: list_run_events
SELECT seq, step, name, duration_ms, failed, detail
FROM run_events
WHERE request_id = :request_id
ORDER BY seq;

-- name: list_run_sources
SELECT s.source_id, s.registry, s.title, s.url, rs.cited
FROM run_sources rs
JOIN sources s ON s.source_id = rs.source_id
WHERE rs.request_id = :request_id
ORDER BY rs.cited DESC, s.source_id;

-- name: list_runs
-- Newest first, one page at a time. Paging is by position, not OFFSET: the caller passes the
-- (started_at, request_id) of the last row it has, so a page costs the same however deep it
-- is and rows are neither skipped nor repeated while new runs arrive. For the first page the
-- caller passes a time later than any run. The index runs_newest_first_idx serves this order.
SELECT r.request_id, r.started_at, r.workflow, r.model, r.status, r.question, r.attempts, r.latency_ms,
       r.total_tokens, r.review_id,
       (SELECT COUNT(*) FROM run_sources rs WHERE rs.request_id = r.request_id AND rs.cited) AS sources_cited
FROM runs r
WHERE (r.started_at, r.request_id) < (:before_started_at, :before_request_id)
  AND (CAST(:status AS TEXT) IS NULL OR r.status = :status)
ORDER BY r.started_at DESC, r.request_id DESC
LIMIT :page_size;

-- name: delete_runs_before
-- Retention: remove runs older than a day. Their events and source links go with them
-- (ON DELETE CASCADE). Reviews are kept; they are the audit trail.
DELETE FROM runs
WHERE day < :before_day AND review_id IS NULL;
