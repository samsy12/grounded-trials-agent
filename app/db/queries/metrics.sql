-- Monitoring queries behind /api/metrics and the dashboard. Each takes :since, the first
-- UTC day to include. The same text runs on SQLite and PostgreSQL, so it uses only what both
-- share: common table expressions, FILTER on aggregates and window functions.
--
-- Percentiles use the nearest-rank definition: the p-th percentile of n values is the value
-- at position ceil(p * n / 100) in sorted order. In integer arithmetic that position is
-- (p * n + 99) / 100.

-- name: metrics_summary
-- Totals, outcomes, token use and response-time percentiles in one row.
WITH scoped AS (
    SELECT request_id, status, attempts, latency_ms, prompt_tokens, completion_tokens, total_tokens
    FROM runs
    WHERE day >= :since
),
ranked AS (
    -- Refused questions return at once and would hide slow answers, so they are left out.
    SELECT latency_ms,
           ROW_NUMBER() OVER (ORDER BY latency_ms, request_id) AS position,
           COUNT(*) OVER () AS n
    FROM scoped
    WHERE status <> 'blocked'
),
latency AS (
    SELECT MAX(latency_ms) FILTER (WHERE position = (50 * n + 99) / 100) AS p50_ms,
           MAX(latency_ms) FILTER (WHERE position = (95 * n + 99) / 100) AS p95_ms
    FROM ranked
),
checks AS (
    SELECT COUNT(*) AS failed_validation_checks
    FROM run_events e
    JOIN scoped s ON s.request_id = e.request_id
    WHERE e.step = 'validate' AND e.failed
),
totals AS (
    SELECT COUNT(*) AS requests,
           COUNT(*) FILTER (WHERE status = 'answered') AS answered,
           COUNT(*) FILTER (WHERE status = 'needs_review') AS needs_review,
           COUNT(*) FILTER (WHERE status = 'no_evidence') AS no_evidence,
           COUNT(*) FILTER (WHERE status = 'blocked') AS blocked,
           COUNT(*) FILTER (WHERE status = 'error') AS error,
           COUNT(*) FILTER (WHERE attempts > 1) AS answers_needing_retry,
           COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
           COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
           COALESCE(SUM(total_tokens), 0) AS total_tokens
    FROM scoped
)
SELECT totals.requests, totals.answered, totals.needs_review, totals.no_evidence, totals.blocked, totals.error,
       totals.answers_needing_retry, totals.prompt_tokens, totals.completion_tokens, totals.total_tokens,
       latency.p50_ms, latency.p95_ms, checks.failed_validation_checks
FROM totals
CROSS JOIN latency
CROSS JOIN checks;

-- name: metrics_daily
-- One row per day that has runs, with a running total (a window function over the grouped rows).
SELECT day,
       COUNT(*) AS requests,
       COUNT(*) FILTER (WHERE status = 'answered') AS answered,
       COUNT(*) FILTER (WHERE status = 'needs_review') AS needs_review,
       COUNT(*) FILTER (WHERE status = 'no_evidence') AS no_evidence,
       COUNT(*) FILTER (WHERE status = 'blocked') AS blocked,
       COUNT(*) FILTER (WHERE status = 'error') AS error,
       COALESCE(SUM(total_tokens), 0) AS total_tokens,
       SUM(COUNT(*)) OVER (ORDER BY day) AS running_requests
FROM runs
WHERE day >= :since
GROUP BY day
ORDER BY day;

-- name: metrics_steps
-- Where the time goes: calls, failures, mean and 95th-percentile duration per step.
-- A tool step is reported under the tool's name.
WITH timed AS (
    SELECT COALESCE(e.name, e.step) AS step, e.duration_ms, e.failed
    FROM run_events e
    JOIN runs r ON r.request_id = e.request_id
    WHERE r.day >= :since
      AND e.duration_ms IS NOT NULL
),
ranked AS (
    SELECT step, duration_ms, failed,
           ROW_NUMBER() OVER (PARTITION BY step ORDER BY duration_ms) AS position,
           COUNT(*) OVER (PARTITION BY step) AS n
    FROM timed
)
SELECT step,
       COUNT(*) AS calls,
       COUNT(*) FILTER (WHERE failed) AS failures,
       AVG(duration_ms) AS mean_ms,
       MAX(duration_ms) FILTER (WHERE position = (95 * n + 99) / 100) AS p95_ms,
       SUM(duration_ms) AS total_ms
FROM ranked
GROUP BY step
ORDER BY total_ms DESC, step;

-- name: metrics_sources
-- The sources that verified answers cite most often.
SELECT s.source_id, s.registry, s.title, s.url,
       COUNT(*) FILTER (WHERE rs.cited) AS times_cited,
       COUNT(*) AS times_shown
FROM run_sources rs
JOIN sources s ON s.source_id = rs.source_id
JOIN runs r ON r.request_id = rs.request_id
WHERE r.day >= :since
GROUP BY s.source_id, s.registry, s.title, s.url
HAVING COUNT(*) FILTER (WHERE rs.cited) > 0
ORDER BY times_cited DESC, times_shown DESC, s.source_id
LIMIT :top_n;

-- name: metrics_reviews
-- What happened to the answers that were sent to a person.
SELECT COUNT(*) AS escalated,
       COUNT(*) FILTER (WHERE q.status = 'pending') AS pending,
       COUNT(*) FILTER (WHERE q.status = 'approved') AS approved,
       COUNT(*) FILTER (WHERE q.status = 'rejected') AS rejected
FROM runs r
JOIN review_queue q ON q.review_id = r.review_id
WHERE r.day >= :since;
