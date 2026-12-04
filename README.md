# Grounded Trials Agent

An LLM agent that answers questions about clinical trials and published studies using only
ClinicalTrials.gov and PubMed. Every statement in an answer cites its source, the agent checks
its own citations before answering, and answers it cannot verify go to a human review queue
instead of to the user.

> Research and portfolio project. Not medical advice, and not for use with patient data.

The repository also contains a [mini study](#mini-study-verified-lay-summaries-of-urologic-oncology-trials)
that uses the same verification ideas to write and check plain-language summaries of urologic oncology trials.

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
  reject them on a token-protected page, and each decision is logged.
- **Safety.** Questions containing what looks like personal health information are refused before
  they are logged or sent to a model. Retrieved text is treated as data: instruction-like sentences
  are removed, and the prompts say so. The web page renders text without HTML, and the server sends a
  strict Content Security Policy.
- **Traceability and monitoring.** Each request writes a JSON-lines trace with every step, tool
  argument, validation result, latency and token count. `/api/metrics` summarizes outcomes, review
  rate, retries, latency and token use.
- **Regression testing.** `pytest` covers each component, and an evaluation suite runs end-to-end
  cases in CI on every push.

## How a question flows through the system

```mermaid
flowchart TD
    Q[Question] --> S{Personal health<br/>information?}
    S -- yes --> B[Blocked, nothing logged or sent]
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

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

**Try the interface offline**, with synthetic records and a scripted model (no key needed):

```bash
DEMO_MODE=1 uvicorn app.server:app --reload
# open http://localhost:8000
```

**Run it for real.** Set an OpenAI-compatible endpoint and a model that supports tool calling in
`.env`, then start the server the same way without `DEMO_MODE`:

| Provider | `LLM_BASE_URL` | Notes |
| --- | --- | --- |
| OpenAI | `https://api.openai.com/v1` | needs `LLM_API_KEY` |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | needs `LLM_API_KEY` |
| Ollama | `http://localhost:11434/v1` | local and free; pick a model with tool support |

Set `NCBI_EMAIL` (NCBI asks API users for a contact address) and `REVIEW_TOKEN` to enable `/review`.

**Run it on Google Colab.** Open [`colab_quickstart.ipynb`](colab_quickstart.ipynb) in Colab. It
installs everything, runs the tests and offline evaluations, draws the LangGraph workflow, shows a
run pausing for review and resuming, runs real questions with a key from Colab Secrets or a free
open model on Colab's GPU, and opens the web page through Colab's port forwarding.

## Evaluation

```bash
pytest                                                          # unit, API and LangGraph tests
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

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/ask` | `{"question": "..."}` returns the result: status, summary, claims, citations, evidence considered, trace ID |
| `GET` | `/api/health` | mode, version and model |
| `GET` | `/api/metrics` | outcomes, review rate, retries, latency, tokens |
| `GET` | `/api/reviews` | pending review items (header `X-Review-Token`) |
| `POST` | `/api/reviews/{id}` | `{"decision": "approved" or "rejected", "note": "..."}` |

## Deploy to Google Cloud Run

```bash
echo -n "YOUR_KEY" | gcloud secrets create llm-api-key --data-file=-
openssl rand -hex 24 | tr -d '\n' | gcloud secrets create review-token --data-file=-
gcloud run deploy grounded-trials-agent --source . --region us-west1 --allow-unauthenticated \
  --max-instances 2 \
  --set-env-vars LLM_BASE_URL=https://api.openai.com/v1,LLM_MODEL=YOUR_MODEL,NCBI_EMAIL=you@example.org \
  --set-secrets LLM_API_KEY=llm-api-key:latest,REVIEW_TOKEN=review-token:latest
```

The API key and review token come from Secret Manager, not the image or the command line; the
service account needs the Secret Manager Secret Accessor role, which `gcloud` offers to grant. Cloud
Run's disk is temporary, so traces and the review queue reset on redeploy; see the next section.

## Limitations and next steps

- The grounding check is lexical. It catches invented IDs, numbers and off-topic claims, but not a
  claim that reuses a source's words to say something it doesn't. Next step: an entailment
  (natural-language inference) check per claim, measured on the live suite.
- Retrieval is BM25 over passages from the API results. Adding embeddings for hybrid ranking would
  help with paraphrased questions.
- Traces and the review queue are local JSON-lines files. In production they belong in a database
  and a logging service with access control and retention rules.
- LangGraph checkpoints are kept in memory, so a run paused for review cannot be resumed after a
  restart. A persistent checkpointer (SQLite or Postgres) would fix that.
- The rate limit is in memory, so it applies per instance.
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
  tracing.py       JSON-lines traces and metrics
  review.py        human review queue
  server.py        Starlette API, security headers, rate limit
  trial_facts.py   key facts from a registry record (mini study)
  summarize.py     one-step and verified summary writers (mini study)
  summary_checks.py  factual, coverage, reading-level and length checks (mini study)
  readability.py   the six readability indices
web/               plain JavaScript front end and reviewer page
evals/             evaluation runner, cases, synthetic fixtures, scripted models
study/             mini study: code, Colab notebook, data and results of the first run
tests/             pytest suite
colab_quickstart.ipynb   run the agent on Google Colab
```

## License

MIT
