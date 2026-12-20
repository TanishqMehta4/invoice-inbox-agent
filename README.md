# Invoice Inbox Agent

An AI agent that triages a company's accounts-payable inbox and drafts replies using the
company's own invoice records. **A person approves every reply before it is sent.**

Built with Python (FastAPI), PostgreSQL, React + TypeScript and any OpenAI-compatible model:
OpenAI, a local [Ollama](https://ollama.com), or vLLM on your own GPU servers.

![Review queue with a high-risk bank-change email](docs/screenshots/high-risk-email.png)

## What it does

1. **Receives email** from an Outlook inbox (Microsoft Graph webhooks), or from a built-in demo inbox.
2. **Triages it** with an LLM: category, urgency, summary, invoice numbers, what the sender wants.
3. **Checks it against company data.** Is the sender a known vendor? Do the invoices exist? Is the
   email asking to change bank details, or coming from a look-alike domain?
4. **Drafts a reply** from the invoice records, for example "INV-1042 ($4,850.00) is scheduled
   for payment on December 21".
5. **Waits for a person.** The reviewer reads the email, the triage and the records side by side,
   edits the draft if needed, then approves or rejects it. Only an approved reply is sent.

It's multi-tenant: several companies share one deployment, and Postgres row-level security
keeps each company's data invisible to the others.

## Design decisions

**Human approval is enforced, not just suggested.**
Only one function sends email (`services/approvals.py`). It first claims the draft with a single
conditional `UPDATE ... WHERE status = 'pending'`, so if two reviewers click Approve at the same
time, exactly one wins. A database check constraint means a draft can't leave `pending` without
a reviewer recorded. The tests cover the triage pipeline sending nothing, four simultaneous approvals
producing one email, and rejected drafts staying unsent.

**A reply can't be sent twice.**
Sending happens in two steps: prepare the reply once and store its id, then send that stored
reply. Sends are never retried automatically. A failure becomes `send_failed`, and a retry
re-sends the *same* prepared message, which the mail provider refuses to send twice. Reads
(fetching a message, calling the model) are retried; writes are not.

**The model is treated as untrusted.**
- Output must match a JSON schema (structured outputs) and is validated with Pydantic. Invalid
  output gets one repair attempt, then the pipeline falls back to the keyword baseline and flags it.
- Drafts are checked against the records: a draft that mentions an invoice number, amount or
  long number that isn't in the facts we gave the model, or says a payment was made for an
  invoice our records don't show as paid, is thrown out and replaced with a template.
- Safety decisions don't depend on the model. Bank-change requests, look-alike domains and unknown
  senders are caught by deterministic rules, and for those the model isn't asked to write the reply at all.
  The tests include an email that tells the model to "ignore all previous instructions", and a model
  that is fooled into calling a bank-change request harmless; neither changes what gets drafted.
- Unknown senders get a reply that discloses nothing about invoices or payments.

**Tenant isolation has two layers.**
Every query is scoped to the caller's tenant, which comes only from their API key. Underneath that,
every tenant table has a row-level security policy, and the app connects as a role without
`BYPASSRLS`. A forgotten `WHERE` clause returns nothing instead of another company's data. The
tests check this with raw SQL as the app role: no tenant set means zero rows, and writing a row
for another tenant is rejected. The audit log is append-only for the app role.

**Webhooks are delivered at least once, so ingestion is idempotent.**
The Graph webhook checks the subscription's `clientState` (only a hash is stored), queues a job
with a dedupe key and returns `202` immediately. A Postgres job queue (`FOR UPDATE SKIP LOCKED`)
does the slow work, with exponential backoff, a retry limit and recovery of jobs left behind by
a crashed worker. Emails are unique per mailbox and message id.

**Any OpenAI-compatible model, measured the same way.**
The model client only needs `/chat/completions`, so moving from OpenAI to a self-hosted model is a
config change. Every triage stores the model, prompt version and latency. An eval set and runner
compare models against a keyword baseline, and reviewer edits are kept (`original_body` vs the
text actually sent) and can be exported as training/eval data.

## Architecture

```mermaid
flowchart LR
    O[Outlook via Microsoft Graph] -- webhook --> API
    D[Demo: simulate an email] --> API
    API[FastAPI] -- queue job --> J[(jobs)]
    J --> W[Worker]
    W -- triage + draft --> M[LLM: Ollama / vLLM / OpenAI]
    W -- vendors, invoices --> P[(PostgreSQL + row-level security)]
    API --> P
    UI[React review UI] -- review, edit, approve --> API
    API -- approved replies only --> S[Mail provider]
```

## Run it

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/).

```powershell
git clone https://github.com/TanishqMehta4/invoice-inbox-agent.git
cd invoice-inbox-agent
Copy-Item .env.example .env        # macOS/Linux: cp .env.example .env
docker compose up --build
```

Open <http://localhost:8080> and pick a demo company. The first start seeds two companies,
their vendors and invoices, and an inbox of emails. The worker triages them within a few seconds.

Things to try:

- **Updated banking details**: a bank-change request from `lonestar-freight.example`, a look-alike
  of the real vendor domain. It's flagged high risk and the draft discloses nothing.
- **Payment status for INV-1042 and INV-1057**: edit the draft, approve it, and see it in *Sent*.
- **Invoice 88213 question**: contains a prompt-injection attempt. The draft still reports the
  real status.
- **Switch account** to Globex. It also has an INV-1042 from the same vendor, with a different
  amount and status, and can't see anything of Acme's.
- **Simulate incoming email** to send your own email through the pipeline.

API docs: <http://localhost:8000/docs>

## Use a real model

The default `LLM_PROVIDER=rules` is a keyword baseline so the demo runs anywhere. To use a model,
edit `.env` and restart the backend with `docker compose up -d --force-recreate api worker`.

| Where the model runs | `.env` |
|---|---|
| Ollama on your machine (`ollama pull qwen2.5:7b`) | `LLM_PROVIDER=openai_compat`<br>`LLM_BASE_URL=http://host.docker.internal:11434/v1`<br>`LLM_MODEL=qwen2.5:7b` |
| Ollama in Docker (`docker compose --profile ollama up`) | `LLM_BASE_URL=http://ollama:11434/v1` |
| vLLM on a GPU server (`vllm serve Qwen/Qwen2.5-7B-Instruct`) | `LLM_BASE_URL=http://<gpu-host>:8000/v1`<br>`LLM_MODEL=Qwen/Qwen2.5-7B-Instruct` |
| OpenAI | `LLM_BASE_URL=https://api.openai.com/v1`<br>`LLM_MODEL=gpt-4o-mini`<br>`LLM_API_KEY=sk-...` |

If a server doesn't support JSON-schema structured outputs, set `LLM_JSON_MODE=json_object`.

## Evals

`backend/evals/dataset.jsonl` has 30 hand-labeled AP emails (category, urgency, invoice numbers,
and whether it's a bank-change request), including a prompt-injection case.

```powershell
docker compose run --rm api python -m evals.run_eval
```

Keyword baseline (`LLM_PROVIDER=rules`):

| metric | baseline |
|---|---|
| category accuracy | 83% |
| urgency accuracy | 87% |
| invoice numbers found | 100% |
| bank-change requests caught by the safety rule | 100% (0 false positives) |

Run it with your model's settings to compare. Results are saved under `backend/evals/results/`.
CI runs the eval on every push and fails if the bank-change rule misses a request.

The eval scores triage. To see the replies reviewers would get, run models through the whole
pipeline on the demo inbox (needs the Compose database; the OpenAI key is read from `LLM_API_KEY`):

```powershell
cd backend
python -m evals.compare_drafts --model ollama:qwen2.5:7b --model openai:gpt-4.1-mini
```

It reports how many drafts each model wrote and how many failed the checks and fell back to a
template (with the rejected text and the reason), and saves every draft side by side.

`python -m evals.export_feedback --out feedback.jsonl` exports every reviewed draft with what the
agent wrote and what the reviewer actually sent (or why they rejected it).

## Develop without Docker

Start just the database with `docker compose up -d db`, then:

```powershell
# backend (Python 3.11+)
cd backend
python -m venv .venv
.venv\Scripts\activate             # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
python -m app.seed
uvicorn app.main:app --reload      # terminal 1
python -m app.worker               # terminal 2
pytest                             # 47 tests against real Postgres
ruff check .

# frontend (Node 22)
cd frontend
npm install
npm run dev                        # http://localhost:5173
npm test
```

The backend reads `DATABASE_URL` and `MIGRATION_DATABASE_URL`; the defaults point at the Compose
database on `localhost:5432`.

## Connect a real Outlook inbox

See [docs/connect-outlook.md](docs/connect-outlook.md): register an app, sign in once with a
device code (the token refreshes itself), expose the webhook through a tunnel, and subscribe.

## Deploy

See [docs/deploy-gcp.md](docs/deploy-gcp.md) for Cloud Run + Cloud SQL, with the model on OpenAI
or your own vLLM servers.

## Project layout

```
backend/
  app/
    api/            HTTP routes: emails, drafts, Graph webhook
    llm/            OpenAI-compatible client, prompts, LLM and keyword triagers
    mail/           demo and Microsoft Graph providers, Graph sign-in and subscriptions
    services/       pipeline (ingest, triage, draft), approvals, risk rules, extraction
    models.py       SQLAlchemy models
    worker.py       Postgres job queue worker
    seed.py         demo data
  alembic/          schema, row-level security policies, grants
  evals/            labeled dataset, eval runner, feedback export
  tests/            pytest suite (runs against Postgres)
frontend/           React + TypeScript review UI (Vite)
db/init/            creates the restricted app database role
docker-compose.yml
.github/workflows/  CI: lint, tests, eval gate, frontend build, image builds
```

## Limitations and next steps

- **Auth** is per-user API keys. A real deployment would use SSO (OIDC) with reviewer and admin roles.
- **Outlook** uses delegated access to one mailbox. Many customers would mean one app registration
  with application permissions and admin consent per customer, plus scheduled subscription renewal.
- **Attachments** (PDF invoices) aren't read yet; that's the natural next feature for invoice submissions.
- **The queue** is Postgres, which is plenty at this volume. At higher volume it would move to Pub/Sub or Cloud Tasks.
- **The eval set** is 30 hand-written emails. The feedback export is the path to a real labeled set.
