# Grounded Trials Agent

An LLM agent that answers questions about clinical trials and published studies using only
ClinicalTrials.gov and PubMed. Every statement in an answer cites its source, the agent checks
its own citations before answering, and answers it cannot verify go to a human review queue
instead of to the user.

> Research and portfolio project. Not medical advice, and not for use with patient data.

It is a small full-stack application: a Python API, a SQL database (SQLite or PostgreSQL) that records
every run, and a JavaScript front end with a monitoring dashboard. It ships as a container, with a
step-by-step guide for deploying it to Google Cloud Run.

The repository also contains a [mini study](#mini-study-verified-lay-summaries-of-urologic-oncology-trials) that uses
the same verification ideas to write and check plain-language summaries of urologic oncology trials. A companion
project, [conmed-review-agents](https://github.com/samsy12/conmed-review-agents), compares a LangGraph team of agents
with single agents on a held-out test set.

## What it does

- **Multi-step tool use.** The model decides which searches to run (`search_trials`, `get_trial`,
  `search_pubmed`) over a few rounds, then hands off to a separate drafting step.
- **Retrieval and grounding.** Retrieved records are split into passages and ranked with BM25, and
  the model sees only the most relevant passages, each tagged with its ID.
- **Structured output.** The answer is forced through a `submit_answer` tool call and validated
  against a schema: a summary plus claims, where each claim lists the IDs that support it.
- **Verification.** Before anything is shown, code checks that every cited ID was in the evidence,
  that each claim's words and numbers appear in the passages it cites, and that the summary adds no
  unsupported numbers or IDs. Problems go back to the model once to fix.
- **Human in the loop.** Answers that still fail, or that cite a source containing instruction-like
  text, are withheld and added to a review queue with the draft and the reasons. Reviewers approve or
  reject them on a token-protected page. Review items and decisions are insert-only rows, so the
  queue is its own audit trail, and the first decision on an item is final.
- **Safety.** Questions containing what looks like personal health information are refused before
  they are stored or sent to a model, and the database has a constraint that rejects the text of a
  refused question even if the code tried to save it. Retrieved text is treated as data:
  instruction-like sentences are removed, and the prompts say so. The web pages render text without
  HTML, and the server sends a strict Content Security Policy.
- **SQL data layer.** Every run is stored with its steps, token counts and sources in a normalized
  schema with foreign keys and check constraints. The SQL is hand-written and kept in `.sql` files:
  versioned migrations and named queries. The same queries run on SQLite and PostgreSQL. See
  [Data model and SQL](#data-model-and-sql).
- **Traceability and monitoring.** Monitoring numbers are computed in SQL from those tables:
  outcomes, review rate, retries, failed checks, response-time percentiles, time per step, token use
  and the most-cited sources. A [dashboard](#dashboard) charts them, and reviewers can open the
  step-by-step trace of any run.
- **Cost and privacy controls.** A daily cap on questions, counted atomically in the database, bounds
  what a public deployment can spend on the model. An optional retention period deletes old
  questions and traces.
- **Regression testing.** `pytest` covers each component, the database tests run on both SQLite and
  PostgreSQL, the front end's chart code has JavaScript unit tests, and an evaluation suite runs
  end-to-end cases. CI runs all of it on every push and also builds the container image and
  smoke-tests it.

## How a question flows through the system

```mermaid
flowchart TD
    Q[Question] --> S{Personal health<br/>information?}
    S -- yes --> B["Blocked: counted, but the text<br/>is not stored or sent"]
    S -- no --> R[Research loop<br/>model calls search tools]
    R -- nothing found --> N[No evidence]
    R --> E[(Evidence store<br/>sanitized records)]
    E --> K[Rank passages with BM25]
    K --> D[Draft: forced submit_answer call]
    D --> V{Verify citations,<br/>word support, numbers}
    V -- problems, one retry left --> D
    V -- still failing --> H[Human review queue]
    V -- passes --> F{Cites a source with<br/>injected instructions?}
    F -- yes --> H
    F -- no --> A[Answer with citations]
```

The workflow exists in two interchangeable versions that return the same results and pass the same
evaluation cases. Choose one with `WORKFLOW` in `.env`:

- **`langgraph`** ([`app/graph.py`](app/graph.py)): a LangGraph state graph. Each box above is a
  node; routing functions on conditional edges handle the research loop and the draft-and-verify
  retry; a checkpointer saves the state after every step; and the human-review step pauses the run
  with `interrupt()`. When a reviewer decides on `/review`, the server resumes the paused run with
  `Command(resume=...)`.
- **`plain`** ([`app/agent.py`](app/agent.py)): the same steps as ordinary Python methods, with no
  framework.

Personal-information screening runs before the graph starts, because the checkpointer stores
whatever enters the graph.

## Data model and SQL

Everything the agent does is recorded in a relational database. SQLite is the default (one file, no
server); set `DATABASE_URL` to a `postgresql://` address to use PostgreSQL. There is no ORM. The SQL
is written by hand and kept in files:

| What | Where |
| --- | --- |
| Schema, as numbered migrations, for each database | [`app/db/migrations/postgresql/`](app/db/migrations/postgresql/0001_initial.sql), [`app/db/migrations/sqlite/`](app/db/migrations/sqlite/0001_initial.sql) |
| Named queries, the same text for both databases | [`app/db/queries/`](app/db/queries): [`runs.sql`](app/db/queries/runs.sql), [`reviews.sql`](app/db/queries/reviews.sql), [`usage.sql`](app/db/queries/usage.sql), [`metrics.sql`](app/db/queries/metrics.sql) |
| Connections, transactions, migration runner, query loader | [`app/db/engine.py`](app/db/engine.py) |
| What the application stores and reads, one transaction per operation | [`app/store.py`](app/store.py) |

```mermaid
erDiagram
    runs ||--o{ run_events : "steps, in order"
    runs ||--o{ run_sources : "read"
    sources ||--o{ run_sources : "shown in"
    reviews |o--o| runs : "escalated from"
    reviews ||--o| review_decisions : "decided once"
    runs {
        text request_id PK
        timestamptz started_at
        date day
        text status
        text question "NULL when refused"
        int latency_ms
        int total_tokens
        text review_id FK
    }
    run_events {
        text request_id PK
        int seq PK
        text step
        text name "which tool"
        float duration_ms
        boolean failed
        jsonb detail
    }
    sources {
        text source_id PK "NCT or PMID"
        text registry
        text title
        text url
    }
    run_sources {
        text request_id PK
        text source_id PK
        boolean cited
    }
    reviews {
        text review_id PK
        text request_id
        text question
        jsonb problems
        jsonb draft
    }
    review_decisions {
        text review_id PK
        text decision
        text note
        timestamptz decided_at
    }
    usage_daily {
        date day PK
        int questions
    }
```

What the SQL does:

- **The schema enforces the rules, not only the code.** Check constraints limit outcomes to the five
  the agent can produce, keep `day` equal to the UTC day of `started_at`, and reject the text of a
  refused question (`runs_blocked_question_not_stored`). Foreign keys tie steps and source links to
  their run and delete them with it. The SQLite tables are `STRICT`, so a value of the wrong type is
  rejected there as it is in PostgreSQL.
- **A review trail that cannot be rewritten.** Reviews and decisions are only ever inserted. A
  decision's primary key is its review, so `INSERT ... ON CONFLICT DO NOTHING` makes the first
  decision final, and the view `review_queue` reports a review without a decision as pending.
- **Monitoring in SQL** ([`metrics.sql`](app/db/queries/metrics.sql)): common table expressions,
  `FILTER` on aggregates, window functions for nearest-rank percentiles (overall and per step, with
  `PARTITION BY`), a running total over grouped rows, and joins from runs to steps, sources and
  reviews.
- **A spending cap that cannot be raced** ([`usage.sql`](app/db/queries/usage.sql)): one
  `INSERT ... ON CONFLICT DO UPDATE ... WHERE questions < :daily_limit RETURNING` statement checks and
  increments the day's counter together.
- **Paging by position, not `OFFSET`** ([`runs.sql`](app/db/queries/runs.sql)): the list of runs
  compares the row value `(started_at, request_id)` with the last row already shown, served by a
  matching index, so pages neither skip nor repeat rows while new runs arrive.
- **Transactions and migrations.** A run, its steps and its sources are saved in one transaction or
  not at all. The dashboard reads all its numbers in one snapshot. Migrations run at startup inside
  a transaction (with an advisory lock on PostgreSQL) and are recorded in `schema_migrations`.

The database tests ([`tests/test_db.py`](tests/test_db.py), [`tests/test_store.py`](tests/test_store.py))
use real databases, not mocks. They run on SQLite everywhere and on PostgreSQL 16 in CI, and cover
migrations and failed migrations, rollback, every constraint above, the daily cap under concurrent
requests, and the SQL metrics against an independent Python calculation on randomly generated runs.

To look at the data yourself:

```bash
sqlite3 data/app.db "SELECT status, COUNT(*) AS runs, ROUND(AVG(latency_ms)) AS mean_ms FROM runs GROUP BY status ORDER BY runs DESC"
```

## Dashboard

![The dashboard: key numbers, questions per day by outcome, how questions ended, time per step, and the most-cited sources](docs/dashboard.png)

*The dashboard in offline demo mode (synthetic records and a scripted model, so the times are tiny).*

`/dashboard` reads `/api/dashboard`, whose numbers come from the queries above, and draws them with
plain JavaScript modules and SVG. There is no chart library and no build step.

- One period control (7, 30 or 90 days) scopes every number on the page.
- Each chart has a legend, a tooltip on hover and on keyboard focus, and a table view of the same
  numbers. The three series colors were checked for separation under simulated color-vision
  deficiency and for contrast on the light and dark surfaces, and a Patterns switch adds line
  textures for readers who cannot tell the colors apart.
- With the reviewer token, the page lists individual runs and shows the trace of any of them: each
  step, what it did, how long it took and which sources the answer cited.
- The geometry and formatting code ([`web/lib/`](web/lib)) has no DOM access and is unit-tested with
  Node's built-in test runner ([`tests/js/`](tests/js)). All text is inserted with `textContent`.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

**Try the interface offline**, with synthetic records and a scripted model (no key needed):

```bash
DEMO_MODE=1 uvicorn app.server:app --reload
# open http://localhost:8000 to ask questions and http://localhost:8000/dashboard for the charts
```

Runs are saved to a SQLite file, `data/app.db`, created on first start. Nothing else needs to be
installed. To use PostgreSQL instead, set `DATABASE_URL` in `.env`.

**Run it for real.** Set an OpenAI-compatible endpoint and a model that supports tool calling in
`.env`, then start the server the same way without `DEMO_MODE`:

| Provider | `LLM_BASE_URL` | Notes |
| --- | --- | --- |
| OpenAI | `https://api.openai.com/v1` | needs `LLM_API_KEY` |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | needs `LLM_API_KEY` |
| Ollama | `http://localhost:11434/v1` | local and free; pick a model with tool support |

Set `NCBI_EMAIL` (NCBI asks API users for a contact address) and `REVIEW_TOKEN` to enable `/review`
and the list of runs on the dashboard.

**Run it on Google Colab.** Open [`colab_quickstart.ipynb`](colab_quickstart.ipynb) in Colab. It
installs everything, runs the tests and offline evaluations, draws the LangGraph workflow, shows a
run pausing for review and resuming, queries the stored runs with SQL, runs real questions with a
key from Colab Secrets or a free open model on Colab's GPU, and opens the web page through Colab's
port forwarding.

## Evaluation

```bash
pytest                                                          # unit, API, database and LangGraph tests
npm test                                                        # JavaScript unit tests (Node 20 or newer, nothing to install)
python -m evals.run_evals --mode replay --workflow langgraph    # offline end-to-end cases, as in CI
python -m evals.run_evals --mode live --report evals/report_live.md   # real sources and model
```

The replay suite ([`evals/cases.yaml`](evals/cases.yaml)) uses synthetic fixtures and a scripted
model to test the pipeline's logic: verified answers, invented citations that get fixed or escalated,
unsupported numbers, injected instructions, personal information, empty results, and a data-source
outage. It must pass at 100% in CI.

The live suite ([`evals/cases_live.yaml`](evals/cases_live.yaml)) measures the real system. It reports:

- **status accuracy:** whether each question ended as expected (answered, blocked, no evidence and so on)
- **citation validity:** whether every citation points to evidence the model was shown
- **expected-citation recall:** whether answers cite the trials or articles a correct answer needs

Fill in `must_cite` for each live case after checking the registry yourself, and add a case whenever
you find a failure.

## Mini study: verified lay summaries of urologic oncology trials

In [BRIDGE-AI 8](https://doi.org/10.3390/curroncol32120696) (Current Oncology, 2025), a generative AI tool
rewrote the ClinicalTrials.gov summaries of 20 recruiting prostate, bladder, kidney and testicular cancer
trials, and the mean Flesch-Kincaid grade level fell from 18.2 to 7.0. The authors did not assess whether the
content was accurate and wrote that human oversight is mandatory. The `study/` folder repeats that design on
about 100 trials and adds the missing accuracy check. For each trial it compares:

- **A.** the registry's brief summary
- **B.** a one-step AI rewrite
- **C.** a verified workflow: the model writes from a key-facts sheet; code checks the draft against the
  structured registry record (numbers, phase, recruitment status, sex, drug codes, topic coverage, reading
  level and length); the model revises once; anything still wrong is held for human review

It reports six readability indices, detected factual errors by type, topic coverage, the review rate, tokens and
latency, run-to-run reproducibility, and a blinded manual review of 40 summaries that measures how well the
automated checks agree with a person. The draft report follows the
[CHART](https://doi.org/10.1186/s12916-025-04274-w) reporting guideline and leaves the Discussion to the author.

```bash
pip install -r requirements-study.txt
python -m study.sample_trials --n-per-cancer 25 --seed 2026  # saves the records and a manifest in study/data
python -m study.run_study                                    # every summary; safe to stop and run again
python -m study.score                                        # tables, figures, review sheet, draft report
# rate study/results/manual_review_sheet.csv against study/results/manual_review_records.md, then:
python -m study.manual_review                                # unblinds and adds the agreement to the report
```

On Google Colab, use [`study/colab_study.ipynb`](study/colab_study.ipynb), which keeps everything in Google Drive.

To add a second model, give it its own files, for example
`python -m study.run_study --out study/data/outputs_claude.jsonl` and
`python -m study.score --outputs study/data/outputs_claude.jsonl --outdir study/results_claude`. The notebook does
this for you when you choose the model in its step 2. Rescoring never replaces an existing manual review sheet.

To check the pipeline without a key or network access, run it on synthetic trials with a scripted model that
plants errors on purpose (CI does this on every push):

```bash
python -m study.sample_trials --offline --out dryrun/trials.jsonl --manifest dryrun/manifest.json
python -m study.run_study --scripted --trials dryrun/trials.jsonl --out dryrun/outputs.jsonl
python -m study.score --trials dryrun/trials.jsonl --outputs dryrun/outputs.jsonl \
  --manifest dryrun/manifest.json --outdir dryrun/results
```

The automated checks are heuristics. They catch wrong numbers, phases, statuses, sex restrictions and drug
codes, but not a wrong meaning expressed in words, such as an overstated benefit. That is why the manual review
is part of the design, and why the report gives its sensitivity and specificity.

### Results so far

The first run used 100 trials: 25 per cancer, drawn at random from the recruiting interventional trials that
ClinicalTrials.gov returned for each cancer on 2 December 2026 (UTC). Two models wrote one-step and verified summaries
for every trial. Full reports: [`study/results/report.md`](study/results/report.md) for qwen2.5:7b, a free open
model run on Colab's CPU, and [`study/results_claude/report.md`](study/results_claude/report.md) for Claude Sonnet 5.5.

"Flagged" means the automated checks (version 2) raised a possible error. Nobody has reviewed the summaries the
checks passed, so these counts are not error rates.

| First run, 100 trials | Registry | qwen one-step | qwen verified | Claude one-step | Claude verified |
| --- | --- | --- | --- | --- | --- |
| Reading grade, median (Flesch-Kincaid) | 17.8 | 8.5 | 7.4 | 7.7 | 7.0 |
| Words, median | 93 | 146 | 116 | 307 | 298 |
| Topics covered, mean (of 6) | 2.9 | 5.1 | 5.5 | 6.0 | 6.0 |
| Flagged by the checks | 0 | 2 | 4 | 0 | 0 |
| Held for human review | | | 3 | | 1 |
| Seconds per summary, median | | 65 | 103 | 5.0 | 5.4 |

What the run showed about the process:

- **Both models cut the reading level from grade 17.8 to about grade 7 to 8.5**, and the verified workflow, which
  asks for grade 8 or below, lowered it further.
- **Most flags from the first version of the checks were false alarms.** Version 1 flagged 24 summaries; checking
  each against its record showed 5 real errors, all from qwen (invented age limits and an invented group size).
  The false alarms came from decimal commas, numbers in lists, numbers written as words, phases named in the
  record, and "women" in a hospital name or a partner's age. Version 2 fixes these. Details:
  [`study/checks_v1_flag_review.md`](study/checks_v1_flag_review.md).
- **A false alarm can make a summary worse.** Told that a correct number (42 per group: 168 people in four equal
  groups) was not in the record, qwen changed it to a wrong one (48). The checks then held it for review.
- **Checks need checks of their own.** The first version of the workflow accepted 3 empty qwen summaries, because
  an empty summary contains nothing wrong. Empty summaries now count as errors.
- **Cost and speed.** Claude took 24 minutes and about $3 for the whole run. qwen was free but took 5 hours 20
  minutes on CPU.
- **Same input, different output.** Run twice on 20 trials, qwen's one-step rewrites changed reading grade by 2.5
  on average even at temperature 0; Claude's, at its default temperature, changed by 1.0.

**Not done yet:** the blinded human review that would show how many errors the checks miss. The sheets and the
records to rate them against are ready in `study/results/` and `study/results_claude/`.

## Related project: medication-review agents

[conmed-review-agents](https://github.com/samsy12/conmed-review-agents) asks whether a LangGraph team of agents
reviews a trial participant's medication list against the trial's eligibility criteria better than one agent. On a
held-out test set of 336 medication lists from 20 urologic-cancer trials, compared in a way fixed before the test was
run, one tool-using agent agreed with the answer key on 335 lists and the team on 309. A follow-up analysis traced
all 27 team errors to checkers applying criteria that are not medication rules in the answer key.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/ask` | `{"question": "..."}` returns the result: status, summary, claims, citations, evidence considered, trace ID |
| `GET` | `/api/health` | mode, version, model, database and daily cap |
| `GET` | `/api/metrics` | all-time outcomes, review rate, retries, failed checks, response-time percentiles, tokens |
| `GET` | `/api/dashboard?days=30` | everything the dashboard shows for the last N days, read in one database snapshot |
| `GET` | `/api/runs?limit=&status=&before=` | reviewers only: runs, newest first, one page at a time |
| `GET` | `/api/runs/{id}` | reviewers only: one run with its steps and sources |
| `GET` | `/api/reviews` | reviewers only: pending review items |
| `POST` | `/api/reviews/{id}` | reviewers only: `{"decision": "approved" or "rejected", "note": "..."}` |

Reviewer endpoints need the header `X-Review-Token`. `POST /api/ask` answers `429` when the per-minute
rate limit or the daily cap is reached.

## Deploy to Google Cloud Run

The container runs anywhere Docker does. [docs/deployment.md](docs/deployment.md) is a step-by-step
guide for Google Cloud Run in which:

- the model API key, the reviewer token and the database address are in Secret Manager, never in the
  image, the repository or the shell history;
- the service runs as its own service account, which can read those three secrets and nothing else;
- PostgreSQL holds the data, because Cloud Run's own disk lasts only as long as an instance;
- at most one instance runs and a daily question cap is set, so the cost has a ceiling.

Once the secrets and the service account exist, deployment is one command:

```bash
gcloud run deploy grounded-trials-agent --source . --region us-west1 --allow-unauthenticated \
  --service-account gta-runtime@PROJECT_ID.iam.gserviceaccount.com --max-instances 1 --timeout 600 \
  --set-env-vars LLM_BASE_URL=https://api.anthropic.com/v1,LLM_MODEL=claude-haiku-5-5,LLM_TEMPERATURE=default,LLM_MAX_TOKENS=16000,LLM_TIMEOUT_S=180,WORKFLOW=langgraph,DAILY_QUESTION_LIMIT=40,NCBI_EMAIL=you@example.org \
  --set-secrets LLM_API_KEY=llm-api-key:1,REVIEW_TOKEN=review-token:1,DATABASE_URL=database-url:1
```

Cloud Build builds the image from the [`Dockerfile`](Dockerfile). The server applies any pending
database migrations when it starts, and a wrong database address stops the new revision from
starting instead of failing the first visitor. CI builds the same image on every push and checks
that it serves a question end to end.

## Limitations and next steps

- The grounding check is lexical. It catches invented IDs, numbers and off-topic claims, but not a
  claim that reuses a source's words to say something it doesn't. Next step: an entailment
  (natural-language inference) check per claim, measured on the live suite.
- Retrieval is BM25 over passages from the API results. Adding embeddings for hybrid ranking would
  help with paraphrased questions.
- Access control is one shared reviewer token. A deployment with several reviewers would need
  accounts, roles and a record of who decided what.
- LangGraph checkpoints are kept in memory, so a run paused for review cannot be resumed after a
  restart; the reviewer's decision is still recorded in the database. A persistent checkpointer
  (SQLite or Postgres) would fix that.
- The per-minute rate limit is in memory, so it applies per instance. The daily cap is in the
  database and holds across instances and restarts.
- A deployment made with the guide would be a public demo, not a service people depend on: it would
  have no uptime monitoring or alerting, and backups would be whatever the database provider keeps.
- Patient data would need a model endpoint covered by a business associate agreement, access
  control, audit logs and a privacy review. This project avoids all of that by refusing patient data.

## Project layout

```
app/
  graph.py         the workflow as a LangGraph state graph, with interrupt-based human review
  agent.py         the same workflow as plain Python methods
  tools.py         tool schemas and the code that runs them
  guardrails.py    personal-information screen, injection cleanup, grounding validator
  retrieval.py     passage splitting and BM25 ranking
  llm.py           OpenAI-compatible client with tool calling and retries
  sources/         ClinicalTrials.gov and PubMed clients
  db/
    engine.py      connections, transactions, migration runner, named-query loader
    migrations/    the schema, as numbered .sql files for PostgreSQL and for SQLite
    queries/       the named SQL queries (runs, reviews, usage, metrics)
  store.py         what the application stores and reads, one transaction per operation
  tracing.py       records the steps of a request and saves the run
  review.py        human review queue
  server.py        Starlette API, security headers, rate limit, daily cap
  trial_facts.py   key facts from a registry record (mini study)
  summarize.py     one-step and verified summary writers (mini study)
  summary_checks.py  factual, coverage, reading-level and length checks (mini study)
  readability.py   the six readability indices
web/               plain JavaScript front end: question page, dashboard, reviewer page
  lib/             chart geometry and formatting, with no DOM access (unit-tested)
evals/             evaluation runner, cases, synthetic fixtures, scripted models
study/             mini study: code, Colab notebook, data and results of the first run
tests/             pytest suite; tests/js holds the JavaScript unit tests
docs/              deployment guide and the dashboard picture
Dockerfile         the image that CI builds and smoke-tests
package.json       runs the JavaScript tests (no dependencies)
colab_quickstart.ipynb   run the agent on Google Colab
```

## License

MIT
