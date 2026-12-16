# Deploying to Google Cloud Run

This guide puts the agent on a public address with:

- **Google Cloud Run** running the container from this repository's `Dockerfile`;
- **Secret Manager** holding the model API key, the reviewer token and the database address;
- a **dedicated service account** that can read those three secrets and nothing else;
- **PostgreSQL** for data that outlives the instance (Cloud Run's own disk is temporary);
- at most **one instance** and a **daily question cap**, so the cost has a ceiling.

Every command runs in [Cloud Shell](https://console.cloud.google.com/), the terminal in the Google
Cloud console (the `>_` button at the top right), which already has `gcloud` and `git`. Nothing is
installed on your own computer. Allow about 30 minutes the first time.

Prices and free allowances quoted here were read from the providers' pages in December 2026. They
change; the links are at the end.

## What you need

1. A Google Cloud project with billing enabled. Cloud Run's quickstarts ask you to verify this
   before anything else.
2. An API key for a model that supports tool calling behind an OpenAI-compatible endpoint. The
   commands below use Claude through Anthropic's endpoint; any provider in `.env.example` works.
3. A PostgreSQL database. Any provider works. The commands were written for a free database from
   [Neon](https://neon.com): create a project, open **Connect**, turn **Connection pooling** off,
   and copy the connection string. It looks like
   `postgresql://USER:PASSWORD@HOST/DATABASE?sslmode=require&channel_binding=require`.

   You can skip the database. The service then keeps its data in a SQLite file inside the
   instance, and the data is gone whenever Cloud Run stops that instance.

## 1. Project and APIs

```bash
export PROJECT_ID=your-project-id        # the ID, not the display name
export REGION=us-west1
gcloud config set project $PROJECT_ID
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com
```

## 2. The code

```bash
git clone https://github.com/samsy12/grounded-trials-agent.git
cd grounded-trials-agent
```

## 3. Secrets

`read -s` hides what you paste and keeps it out of the shell history. Run the three commands **one at
a time**: each of the first two waits for you to paste a value and press Enter, and would take a
command pasted after it as that value.

The model API key:

```bash
read -rs -p "Model API key: " VALUE && printf '%s' "$VALUE" | gcloud secrets create llm-api-key --data-file=- ; unset VALUE; echo
```

The database address (skip this one if you have no database):

```bash
read -rs -p "Database address: " VALUE && printf '%s' "$VALUE" | gcloud secrets create database-url --data-file=- ; unset VALUE; echo
```

A random reviewer token:

```bash
openssl rand -hex 24 | tr -d '\n' | gcloud secrets create review-token --data-file=-
```

The reviewer token is random and never shown. When you need it for `/review` or the dashboard:

```bash
gcloud secrets versions access latest --secret=review-token; echo
```

## 4. A service account that can read only these secrets

```bash
gcloud iam service-accounts create gta-runtime --display-name "Grounded Trials Agent (runtime)"
export RUNTIME_SA=gta-runtime@$PROJECT_ID.iam.gserviceaccount.com
sleep 20   # a new service account takes a few seconds to become usable
for SECRET in llm-api-key database-url review-token; do
  gcloud secrets add-iam-policy-binding $SECRET \
    --member "serviceAccount:$RUNTIME_SA" --role roles/secretmanager.secretAccessor
done
```

## 5. Let Cloud Build build from source

Deploying from source builds the image with Cloud Build, which runs as the Compute Engine default
service account and needs the Cloud Run Builder role. The grant can take a couple of minutes to
take effect.

```bash
export PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')
gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member "serviceAccount:$PROJECT_NUMBER-compute@developer.gserviceaccount.com" \
  --role roles/run.builder
```

## 6. Deploy

Replace the e-mail address (NCBI asks users of its API for a contact address). Answer `y` if
`gcloud` asks to create the Artifact Registry repository `cloud-run-source-deploy`.

```bash
gcloud run deploy grounded-trials-agent --source . --region $REGION --allow-unauthenticated \
  --service-account $RUNTIME_SA --max-instances 1 --timeout 600 \
  --set-env-vars LLM_BASE_URL=https://api.anthropic.com/v1,LLM_MODEL=claude-haiku-5-5,LLM_TEMPERATURE=default,LLM_MAX_TOKENS=16000,LLM_TIMEOUT_S=180,WORKFLOW=langgraph,DAILY_QUESTION_LIMIT=40,NCBI_EMAIL=you@example.org \
  --set-secrets LLM_API_KEY=llm-api-key:1,REVIEW_TOKEN=review-token:1,DATABASE_URL=database-url:1
```

The build takes a few minutes. The last line printed is the **Service URL**.

What the settings do:

| Setting | Why |
| --- | --- |
| `--service-account` | the service runs with the least access it needs |
| `--max-instances 1` | bounds the cost, and keeps the in-memory rate limit and paused reviews in one process |
| `--timeout 600` | a question that needs several model calls is not cut off |
| `DAILY_QUESTION_LIMIT=40` | at most 40 questions a day reach the model, counted in the database |
| `llm-api-key:1` | secrets are pinned to a version, as Google recommends for environment variables |

Two variations:

- **No model, no cost:** replace the `LLM_...` variables with `DEMO_MODE=1` and drop `LLM_API_KEY`
  from `--set-secrets`. The site then answers from synthetic records with a scripted model and says
  so on every page.
- **No PostgreSQL:** drop `DATABASE_URL` from `--set-secrets`.

## 7. Check it

```bash
export URL=$(gcloud run services describe grounded-trials-agent --region $REGION --format='value(status.url)')
curl -s $URL/api/health; echo
curl -s -X POST $URL/api/ask -H 'Content-Type: application/json' \
  -d '{"question": "Which phase 3 prostate cancer trials are recruiting in Los Angeles?"}' | head -c 600; echo
curl -s "$URL/api/dashboard?days=7" | head -c 300; echo
```

`/api/health` should report `"database":"postgresql"` and `"mode":"live"`. Then open `$URL` and
`$URL/dashboard` in a browser.

If the new revision does not start, read its log. A wrong database address shows up as
`could not connect to PostgreSQL`; the server refuses to start rather than run without its database.

```bash
gcloud run services logs read grounded-trials-agent --region $REGION --limit 50
```

## Updating, rolling back, turning off

- **Update:** `git pull`, then run the deploy command from step 6 again. Pending database
  migrations are applied when the new revision starts.
- **New secret value:** `printf '%s' "$VALUE" | gcloud secrets versions add llm-api-key --data-file=-`,
  then deploy again with the new version number (`llm-api-key:2`).
- **Roll back:** in the console, open the service, then **Revisions**, and send traffic to the
  previous revision.
- **Turn off:** `gcloud run services delete grounded-trials-agent --region $REGION`. Delete the
  three secrets and the database project too if you are finished with them.

## What it costs

- **Cloud Run.** With the default request-based billing you pay only while a request is being
  handled. The monthly free allowance per billing account is 180,000 vCPU-seconds, 360,000
  GiB-seconds and 2 million requests. A demo that answers a few dozen questions a day stays far
  inside it.
- **Building.** Cloud Build includes 2,500 free build-minutes a month; one build of this image takes
  a few. Artifact Registry stores the image and is free up to 0.5 GB.
- **Database.** Neon's Free plan costs nothing: 1 GB of storage and 100 compute-hours a month per
  project, with the database pausing after five minutes without connections. The first request
  after a pause is a little slower while it wakes.
- **The model.** This is the only cost that grows with use, and the daily cap bounds it. With Claude
  Haiku 5.5 at $0.10 per million input tokens and $0.50 per million output tokens, and the limits
  in this code (at most five model calls per question and 16,000 output tokens per call), a question
  cannot cost more than about five cents and normally costs a small fraction of a cent. The dashboard
  shows the real number of tokens per question.

## Sources

- Cloud Run: [deploy from source](https://docs.cloud.google.com/run/docs/deploying-source-code),
  [secrets](https://docs.cloud.google.com/run/docs/configuring/services/secrets),
  [pricing](https://cloud.google.com/run/pricing)
- [Cloud Build pricing](https://cloud.google.com/build/pricing)
- [Neon plans](https://neon.com/docs/introduction/plans)
- [Claude model pricing](https://platform.claude.com/docs/en/about-claude/pricing)
