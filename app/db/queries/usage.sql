-- The daily cap on questions sent to the model, which bounds what a public deployment can spend.

-- name: reserve_question
-- Count one more question for the day unless the cap is reached. Check and increment are a
-- single statement, so two requests arriving together cannot both take the last place.
-- Returns the new count, or no row when the day is full.
INSERT INTO usage_daily (day, questions)
VALUES (:day, 1)
ON CONFLICT (day) DO UPDATE
SET questions = usage_daily.questions + 1
WHERE usage_daily.questions < :daily_limit
RETURNING questions;

-- name: get_usage
SELECT questions
FROM usage_daily
WHERE day = :day;
