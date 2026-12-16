-- The human-review queue. Reviews and decisions are insert-only; the view review_queue
-- (see the migrations) joins them and reports a review without a decision as 'pending'.

-- name: insert_review
INSERT INTO reviews (review_id, request_id, created_at, question, problems, draft, evidence_ids)
VALUES (:review_id, :request_id, :created_at, :question, :problems, :draft, :evidence_ids);

-- name: list_reviews
-- :status is 'pending', 'approved' or 'rejected'; NULL lists everything.
SELECT review_id, request_id, created_at, question, problems, draft, evidence_ids,
       status, reviewer_note, resolved_at
FROM review_queue
WHERE (CAST(:status AS TEXT) IS NULL OR status = :status)
ORDER BY created_at, review_id;

-- name: get_review
SELECT review_id, request_id, created_at, question, problems, draft, evidence_ids,
       status, reviewer_note, resolved_at
FROM review_queue
WHERE review_id = :review_id;

-- name: decide_review
-- The first decision stands: a second one for the same review changes nothing and returns no row.
INSERT INTO review_decisions (review_id, decision, note, decided_at)
VALUES (:review_id, :decision, :note, :decided_at)
ON CONFLICT (review_id) DO NOTHING
RETURNING review_id;
