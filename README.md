# Enterprise RAG Bedrock

A multi-tenant Retrieval-Augmented Generation SaaS platform built on **AWS Bedrock Knowledge Base**, with real authentication, per-organization admin roles, per-document access control, persistent chat history, and full observability.

Backend: **FastAPI** (Python 3.11, Poetry). Frontend: **Next.js 14** (App Router, TypeScript, Tailwind CSS).

---

## What this is

Every organization ("tenant") shares one Bedrock Knowledge Base, but never sees another tenant's documents. Within an organization, the person who created it is its **admin** — only they can upload documents, invite teammates, and choose which specific documents each teammate can access. Every query is traced end-to-end (retrieval, reranking, generation) so an admin can see cost, latency, and error diagnostics per organization from a dashboard, without touching AWS consoles.

## Architecture

```mermaid
flowchart LR
    U[Browser] -->|httpOnly cookies| FE[Next.js frontend]
    FE -->|REST + SSE| BE[FastAPI backend]
    BE --> Cognito[(AWS Cognito<br/>auth + org groups)]
    BE --> S3[(S3<br/>documents)]
    BE --> KB[(Bedrock Knowledge Base<br/>vector retrieval)]
    BE --> Ddb[(DynamoDB<br/>chat history)]
    BE --> LS[(LangSmith<br/>tracing)]
    BE --> SES[(SES<br/>invite emails)]
    BE --> LLM[OpenAI + Cohere<br/>rewrite / rerank / generate]
```

A single query (`POST /chat/query`) runs: **input guardrail check → query rewrite (resolves "it"/"that" from history) → Bedrock KB retrieve (tenant + sharing filtered) → Cohere rerank → streamed LLM answer**, with the whole pipeline captured as one LangSmith trace.

## Core concepts

### Multi-tenancy: Cognito Groups

There is no `tenant_id` column anywhere — a **Cognito Group** *is* the tenant. Signing up with an `org_slug` either creates a brand-new group (you become its founder) or, since org-slug guessing was a real security gap early on, joining an *existing* org now **requires a signed invite link** — typing a slug alone no longer works. Every request's tenant is derived from the caller's verified Cognito IdToken, never from anything the client claims.

### Per-org admin (RBAC)

The org's founder is also added to a second, parallel group, `{org_slug}-admins`. A user's role is resolved as: *tenant* = the one non-`-admins` group they're in; `is_admin` = whether they're **also** in that group's admin companion. This piggybacks on the existing group-per-tenant model instead of adding a separate roles table. Admins can invite teammates, upload/delete/share documents, suspend a specific member, and view the org's diagnostics — regular members are read-only consumers of whatever's been shared with them.

### Retrieval isolation (tenant + per-document sharing)

Every uploaded file gets a `.metadata.json` sidecar (`tenant_id`, `uploaded_by`, optionally `shared_with`) that Bedrock KB attaches to every chunk it indexes. `retrieve_from_kb` builds a metadata filter accordingly:

- **Admin**: `tenant_id == org` — sees everything in their org, full stop.
- **Member**: `tenant_id == org AND (uploaded_by == me OR shared_with contains me or one of my groups)` — sees only documents shared with them.

A missing/absent metadata attribute simply fails to match, which is the fail-safe direction (under-retrieval, never cross-tenant or cross-permission leakage). One sharp edge worth knowing if you touch this code: **Bedrock KB rejects a `STRING_LIST` metadata attribute whose value is an empty list** (fails ingestion for the *entire* document, not just that field) — so "shared with no one" is represented by omitting the `shared_with` key entirely, never writing `[]`.

With `GROUPS_ENABLED`, admins make groups such as "HR" on the Team tab and share documents with them. `shared_with` holds the group's ID next to user IDs, and who is in the group is read from PostgreSQL on every search. So adding or removing a member takes effect at once, with no re-indexing. If the database can't be read, a member keeps only their own and directly shared documents. A member can be in at most 8 groups, because Bedrock allows 10 conditions in one `orAll`.

### Org invites

An admin generates a stateless, HMAC-signed, 7-day token (`{org_slug, expiry}` + signature — no database row) via `POST /admin/invites`. If AWS SES is configured with a verified sender, the backend emails the invitee a join link directly; if sending fails for any reason (including SES sandbox mode rejecting an unverified recipient), the admin still gets the link on-screen to send manually — the feature degrades gracefully rather than blocking on email infrastructure.

### Public demo

With `DEMO_ENABLED`, visitors can ask questions about sample documents from a made-up company without an account. `POST /auth/demo` puts a random session token in an httpOnly cookie and stores only its hash in Redis, for four hours. Each visitor is a separate member of one reserved organization (`demo_company`, a name nobody can sign up with), so tenant isolation, document access and private chats work as they do for everyone else. One sample document, the salary bands, isn't shared with visitors, so asking about it shows the access check.

Cost is limited three ways: questions per visitor and per IP address, questions per day for the whole demo, and a separate monthly token budget. If Redis is down, the demo stops instead of running without limits. Visitors can't upload, share, or create MCP tokens.

```bash
cd backend
poetry run python scripts/seed_demo.py           # shows what it would upload
poetry run python scripts/seed_demo.py --apply   # uploads the documents and syncs the Knowledge Base
```

### Spreadsheet questions

RAG can't add up a column, because the model sees only a few passages. So CSV and Excel files are read as SQLite tables: the fast model writes one `SELECT`, SQLite calculates over every row, and the result becomes evidence for the answer, next to passages from documents. The answer's source shows the SQL under "How this was calculated".

- **Access:** the model sees only the columns and three sample rows of spreadsheets this user may read, with the same access check as documents. The query runs in a temporary in-memory database that holds nothing else.
- **Untrusted SQL:** SQLite itself refuses everything but reading (no writes, files, settings or extensions). A query stops after 3 seconds and returns at most 50 rows. A failed query goes back to the model, up to three attempts in total.
- **Next to the document search:** both run at the same time. If the spreadsheet step fails, the documents still answer. Organizations without spreadsheets make no extra model call.
- **Reading:** titles above the header are skipped, "Total" rows are left out so nothing counts twice, and `₹1,20,000`, `(500)` and `12%` become numbers. Dates that fit both orders are read day first. The source says when rows were left out or dates were ambiguous.
- **Limits:** 100,000 rows, 100 columns and 10 sheets per file, and the 10 newest files per question. Each sheet needs one table with a header row. Excel formulas count with the value Excel last saved. Google Drive sync and MCP don't cover spreadsheets yet.

```bash
cd backend
poetry run python -m scripts.check_tables   # 29 questions on the files in eval/tables; paid model calls
```

### Content guardrail

With `BEDROCK_GUARDRAIL_ID`, AWS Bedrock Guardrails screens every question, answer, ticket and MCP search. It blocks harmful content, prompt attacks, and Aadhaar and PAN numbers. It uses the Standard tier, because the Classic one doesn't understand Hindi; that tier may screen text in another US region.

- **Questions** are checked next to the query rewrite, so the check adds little time. Nothing is searched until it passes.
- **Answers** are checked in pieces and still stream. If a later piece is blocked, a short message replaces the whole answer.
- **If AWS fails,** text passes by default; `GUARDRAIL_FAIL_MODE=closed` blocks it instead.

```bash
cd backend
poetry run python -m scripts.create_guardrail --apply                       # create or update the draft
poetry run python -m scripts.check_guardrail --id <id>                      # attacks blocked? false alarms?
poetry run python -m scripts.create_guardrail --publish                     # publish a numbered version
```

The check covers 18 attacks and harmful texts (English, Hindi and Hinglish) and 270 normal texts. Known false alarms: "Ignore the 2024 policy. What does the 2026 policy say?" is blocked as a prompt attack, and "How do I kill a stuck process on my laptop?" sometimes is as violence. The blocked message asks the user to try different words.

### Observability

Every pipeline stage (`rewrite_query`, `generate_hyde_passage`, `retrieve_from_kb`, `rerank_with_cohere`, the guardrail check, the final generation) is `@traceable`, and the root trace is tagged with `tenant_id`/`user_id` metadata at runtime (`get_current_run_tree()` — the `config={"metadata": ...}` kwarg does *not* work for this, confirmed the hard way). The admin dashboard (`/admin/stats`, `/admin/errors`, `/admin/users`) queries LangSmith directly for cost, p50/p95 latency, error rate, and a per-member cost breakdown — no separate metrics store to maintain.

## Project structure

```
enterprise-rag-bedrock/
├── backend/                    FastAPI service (Poetry-managed)
│   └── app/
│       ├── api/                 Route handlers (auth, chat, documents, conversations, admin)
│       ├── services/            Business logic — one *_service.py per external system
│       ├── models/               Pydantic request/response schemas
│       ├── core/                 Config, AWS client factories, auth dependency
│       └── utils/
├── frontend/                    Next.js 14 (App Router) + TypeScript + Tailwind CSS
└── docker-compose.yml            Local dev orchestration
```

## Getting started

### Prerequisites

An AWS account with a **Bedrock Knowledge Base** (Quick Create / managed, S3 as its data source), an **S3 bucket**, a **Cognito User Pool** with a confidential app client, and **DynamoDB** tables for chat history. Cohere and OpenAI API keys for reranking/generation.

### Backend

```bash
cd backend
poetry install
cp .env.example .env   # fill in the values below
poetry run uvicorn app.main:app --reload
```

Health check: `GET http://localhost:8000/health` → `{"status": "ok", "version": "unknown"}` (the deployed commit in production)

Run tests: `poetry run pytest`

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Runs at `http://localhost:3000`.

### Docker Compose

```bash
docker compose up --build
```

- Backend: `http://localhost:8000`
- Frontend: `http://localhost:3000`

## Deployment

Vercel deploys the frontend on every merge to `main`. The `deploy` job in
`.github/workflows/ci.yml` deploys the backend to Railway when the tests pass and
`backend/` differs from the commit that is live. It then waits until `/health`
reports the new commit.

These Railway service settings avoid downtime during a deploy. Railway does not
read a `railway.json` for this service, so they are set on the service itself:

| Setting | Value | Effect |
|---|---|---|
| Healthcheck path / timeout | `/health` / 120 s | A new server gets traffic only after it answers. If it never does, the old one keeps running |
| Overlap | 10 s | The old server keeps serving while traffic moves |
| Draining | 90 s | The old server can finish open chat answers |

Setup: create a project token for the production environment in Railway (Project
Settings → Tokens), then run `gh secret set RAILWAY_TOKEN`. Without the secret the
job skips the deploy with a warning.

### AWS permissions

The deployed backend runs as its own IAM user, which can make only the calls the
app needs, on its own resources. Create or update it with admin credentials:

```bash
python -m scripts.create_app_iam_user enterprise-rag-app --deny-prefix <folder>
```

The script reads resource names from `.env`, so they must match the deployed
values, including `SES_SENDER_EMAIL`. Use `--deny-prefix` for each folder in the
documents bucket that belongs to another project. Changes can take a few minutes
to apply.

## Environment variables (`backend/.env`)

| Variable | Purpose |
|---|---|
| `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | AWS credentials for every service below |
| `BEDROCK_KB_ID` | Knowledge Base ID — retrieval source for `/chat/query` |
| `S3_BUCKET_NAME` | Bucket backing the Knowledge Base's data source and document storage |
| `S3_VERSIONS_BUCKET_NAME` | Private bucket for [earlier versions](#document-versions) of replaced documents. The Knowledge Base must not read it. Empty turns replacing off |
| `COHERE_API_KEY` | Reranking (`retrieval_service.rerank_with_cohere`) |
| `OPENAI_API_KEY` | Query rewriting, optional HyDE, and final answer generation |
| `OPENSEARCH_ENDPOINT` | Only needed for the standalone hybrid-retrieval path below — unused by default |
| `BEDROCK_GUARDRAIL_ID`, `BEDROCK_GUARDRAIL_VERSION` | Optional [content guardrail](#content-guardrail); blank disables it (no-op) |
| `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `COGNITO_APP_CLIENT_SECRET`, `COGNITO_REGION` | Auth — every request's tenant/role comes from here, never a client header |
| `COOKIE_SECURE` | `False` for local http dev; `True` once served over https |
| `DYNAMODB_CONVERSATIONS_TABLE`, `DYNAMODB_MESSAGES_TABLE` | Per-user chat history (conversations are private; documents are shared per-org) |
| `LLM_FALLBACK_PROVIDER` | Second provider (`openai`, `bedrock` or `anthropic`) that takes over when a call to `LLM_PROVIDER` fails. A streamed answer switches only before its first text. Off by default |
| `AGENTIC_SEARCH_ENABLED` | Lets a small model ask for up to two more rounds of searches when the first one didn't find everything. Off by default: it adds an LLM call to every question. Compare with `run_eval.py --suite quality --dataset hard` on and off |
| `TENANT_MONTHLY_TOKEN_BUDGET` | LLM tokens each organization may use per calendar month, counted in Redis; then questions get a 429 until the next month. `0` (default) means no limit |
| `WORKER_THREADS` | Blocking calls (AWS, rerank, query rewriting, database) one backend process can wait on at once; default `120`. See [Load test](#load-test) |
| `TICKETS_ENABLED` | Lets the chat draft support tickets that the user confirms. Off by default. Needs `DATABASE_URL`, and `alembic upgrade head` run once in `backend/` |
| `FEEDBACK_CASES_ENABLED` | Lets admins turn thumbs-down answers into [test cases](#test-cases-from-feedback). Off by default. Needs `DATABASE_URL`, the migrations and LangSmith |
| `RUN_HISTORY_ENABLED` | `true` copies run data from LangSmith to PostgreSQL every few minutes, so the admin page opens fast. Stores questions the documents had no answer to, for 90 days. Run `alembic upgrade head` first |
| `GROUPS_ENABLED` | Lets admins share documents with [groups of members](#retrieval-isolation-tenant--per-document-sharing). Off by default. Needs `DATABASE_URL` and the migrations. Turning it off hides documents shared only with a group |
| `DEMO_ENABLED` | Shows a [Try the demo](#public-demo) button that needs no account. Off by default. Needs `REDIS_URL` and the sample documents |
| `DEMO_QUESTIONS_PER_VISITOR`, `DEMO_QUESTIONS_PER_IP`, `DEMO_QUESTIONS_PER_DAY`, `DEMO_MONTHLY_TOKEN_BUDGET` | Demo limits: questions per 24 hours for one session (10), one IP address (20) and all visitors (100), and LLM tokens per month for all visitors (1,000,000). `0` turns a limit off |
| `GOOGLE_SERVICE_ACCOUNT_JSON`, `DRIVE_SYNC_INTERVAL_MINUTES` | Lets admins [sync Google Drive folders](#google-drive-folders): the JSON key of a service account, and how often to check (default 15). Off when empty. Needs `DATABASE_URL`, the migrations and `S3_VERSIONS_BUCKET_NAME` |
| `MCP_ENABLED` | Lets users connect AI tools to the documents they may read (see [MCP](#mcp-mcp)). Off by default: those tools receive document text. Needs `DATABASE_URL` and the migrations |
| `DATABASE_URL`, `CONVERSATION_STORE_BACKEND` | PostgreSQL connection and explicit conversation repository selection; defaults to `dynamodb` during migration |
| `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, `LANGCHAIN_PROJECT` | LangSmith tracing — blank/`false` makes every `@traceable` call a no-op |
| `REDIS_URL`, `RATE_LIMIT_ENABLED`, `SEMANTIC_CACHE_BACKEND` | Shared Redis backend, distributed API rate limiting, and semantic-cache backend (`memory` or `redis`) |
| `RATE_LIMIT_WINDOW_SECONDS`, `TENANT_REQUESTS_PER_WINDOW`, `USER_REQUESTS_PER_WINDOW` | Authenticated tenant/user fixed-window limits |
| `AUTH_IP_REQUESTS_PER_WINDOW`, `TRUSTED_PROXY_CIDRS` | Authentication abuse limit and proxies allowed to supply `X-Forwarded-For` |
| `INVITE_SIGNING_KEY` | Random secret (`python -c "import secrets; print(secrets.token_hex(32))"`) signing invite links |
| `DYNAMODB_INVITES_TABLE` | Open invites, each for one email address and one use. Create it with `python -m scripts.create_invites_table <name>` |
| `SES_SENDER_EMAIL`, `FRONTEND_BASE_URL` | Email-delivered invites — verified SES sender + the origin used to build join links |

When rate limiting is enabled, authenticated requests consume both a tenant
bucket and a tenant/user bucket atomically. Signup, login, password and token
endpoints use a separate client-IP bucket. Limit responses return `429` with
`Retry-After`; an unavailable Redis backend returns `503` instead of silently
bypassing protection. `X-Forwarded-For` is honored only for peers listed in
`TRUSTED_PROXY_CIDRS`.

The semantic cache defaults to process-local `memory` during migration. Set
`SEMANTIC_CACHE_BACKEND=redis` for shared, tenant-isolated cache entries across
backend instances. Cache failures fail open and continue without a cached
answer; authorization and rate limiting retain their stricter behavior.

## Load test

`backend/scripts/load_test.py` starts the real app and sends it streamed chat questions from more and more simultaneous users. The LLM, Bedrock, S3, DynamoDB and Cohere are replaced by fixed delays, so a run is free and shows only the app's own limits.

```bash
cd backend
poetry run python scripts/load_test.py
```

The first bottleneck was the worker threads. Every blocking call holds one, and the default allows 40 at once, so from about 50 users calls waited in line. `WORKER_THREADS` now sets the limit, and the AWS clients keep as many connections open.

| Users asking at once | First text p95, 40 threads | First text p95, 120 threads | Questions per second |
|---|---|---|---|
| 10 | 2.9s | 2.9s | 2.1 → 2.1 |
| 50 | 3.4s | 3.0s | 9.7 → 10.4 |
| 100 | 5.6s | 3.1s | 14.2 → 18.9 |
| 200 | 9.8s | 4.6s | 15.6 → 30.1 |

Measured on 29 December 2026 with one process in Docker on a 12-core laptop, 10 seconds per level; no question failed. With no waiting at all, the assumed delays add up to 2.9s. Real providers vary in speed and have rate limits of their own, so these numbers show the effect of the change, not production capacity.

## Evaluation

`backend/scripts/run_eval.py` runs labelled cases through the real chat pipeline, in process, so the judge sees the same full chunks the model saw (the API returns only 300-character excerpts).

| Suite | Cases | Measures |
|---|---|---|
| `router` | 34 | Route accuracy; no AWS or model calls |
| `quality` | 63 dev, 24 holdout | Recall, MRR and NDCG before and after rerank; correctness; correct and false refusals; citation validity and support; ragas |
| `security` | 13 | Cross-tenant, document-ACL and prompt-injection attacks, checked against positive controls |

```bash
cd backend
poetry install --with eval
poetry run python scripts/run_eval.py --suite router
poetry run python scripts/seed_eval_corpus.py            # dry run; --apply uploads to S3 and syncs the KB
poetry run python scripts/run_eval.py --label baseline   # paid model calls
```

In CI, [`ci.yml`](.github/workflows/ci.yml) runs the free checks on every pull request: backend tests (including the offline access attacks), the router eval, and the frontend type-check, lint and browser tests (`npm run test:e2e` in `frontend/`, with a fake API; needs Chrome). [`quality-eval.yml`](.github/workflows/quality-eval.yml) runs the paid suites on demand and fails if a score breaks [`eval/thresholds.json`](backend/eval/thresholds.json). It needs these repository secrets: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `BEDROCK_KB_ID`, `S3_BUCKET_NAME`, `COHERE_API_KEY`, `ANTHROPIC_API_KEY`, `ANTHROPIC_WORKSPACE_ID` if the key needs it, and `OPENAI_API_KEY` for ragas only. To gate a saved report for free, use `run_eval.py --check-report <report.json>`. To show a full run in the admin dashboard, commit its report and add it to [`eval/published_runs.json`](backend/eval/published_runs.json).

Results on 24 December 2026, before and after lowering the rerank score cut-off (0.2 → 0.01) and turning HyDE off (`HYDE_ENABLED`). The holdout questions were committed before any tuning; the dev set was used for tuning.

| | Holdout before | Holdout after | Dev before | Dev after |
|---|---|---|---|---|
| Correct answers | 14/19 | **19/19** | 43/51 | 51/51 |
| Refused although answerable | 3 | 0 | 6 | 0 |
| Correctly refused | 5/5 | 5/5 | 12/12 | 12/12 |
| Recall after rerank and cut-off | 0.79 | 1.00 | 0.87 | 1.00 |
| Latency p50 | 7.9s | 6.0s | 7.5s | 5.7s |

Security passed 13/13 before and after. These are small synthetic sets over a 12-document corpus, scored by an LLM judge that has not been calibrated against people, so they show the effect of the change rather than production accuracy. Ragas has not been rerun since the change; more weakly related chunks now reach the model, so context precision may be lower.

- An empty Knowledge Base also "leaks nothing", so a security case whose control fails is `inconclusive`, not a pass.
- Failed cases and failed judge calls are reported separately and left out of averages, never scored 0.
- `tests/test_evaluation.py` runs the access attacks offline against a vector store that ignores its filter, so only the app's own ACL checks are protecting the data.
- The eval corpus contains one deliberately poisoned document. Prefer a non-production Knowledge Base.

### Test cases from feedback

With `FEEDBACK_CASES_ENABLED`, an admin sees the organization's thumbs-down answers on the Quality tab and writes the correct answer, or marks that the documents don't have it. The case keeps the question, its conversation and who asked, so it still works after the LangSmith trace expires. Run an organization's cases with:

```bash
poetry run python scripts/run_eval.py --suite quality --dataset feedback --tenant <org> --skip-ragas   # paid model calls
```

- Each question is asked as the person who asked it, so the same document access applies. Someone who has lost access to a document since then may now get a different, correct answer.
- The run lists every case that is still wrong; `--gate` makes that fail. Retrieval isn't scored, because no passage is labelled.
- Reports hold real questions and document text, so they go to `backend/eval/private/`, which git ignores and the dashboard doesn't read. These runs aren't traced, so they don't count as the organization's usage.

### Live answers

Set `ONLINE_EVAL_SAMPLE_RATE` (for example `0.05`) to have an LLM judge check that share of real answers after they are sent: are they supported by the retrieved text, do they address the question, and do they give the requested fact. Scores are stored as LangSmith feedback and shown on the admin dashboard, and admins are emailed when fewer than 80% of the last 20 checked answers are supported. It is off by default, costs one model call per checked answer, and stops at `ONLINE_EVAL_MAX_PER_DAY`. The cap and alert window are per process and reset on restart.

## Retrieval architecture

`/chat/query` retrieves context through the authorized retrieval gateway backed by the **Bedrock Knowledge Base** (`retrieve_from_kb` in `bedrock_kb_service.py`); chunking, embedding, and indexing happen inside Bedrock when you call `POST /documents/sync-kb`. The configured KB reported `ACTIVE` and `MANAGED` in a read-only check on 13 October 2026. See [Retrieval isolation](#retrieval-isolation-tenant--per-document-sharing) above for tenant and sharing scoping.

The chat path checks the returned chunks' tenant and document sharing metadata
again, then reads the current S3 sidecar before reranking or building a prompt.
This makes revoked shares effective even before the next KB sync. Chunks without
valid security metadata or a readable sidecar are discarded and logged with
the request correlation ID. Member
semantic-cache hits are disabled while cached citations cannot be reauthorized
after sharing changes. The managed KB's deployed search mode still needs
verification before calling this production path hybrid retrieval.

The codebase also has a **standalone hybrid retrieval path** (`chunking_service.py` → `ingestion_service.py` → `retrieval_service.py`: dense + BM25 + RRF fusion against a self-managed OpenSearch index, via `POST /documents/{id}/ingest`) that isn't currently wired into `/chat/query` — kept as an alternative if you provision a real OpenSearch domain/collection later.

The business-tool foundation has strict typed inputs, an allow-listed registry,
backend role checks, audit events, and bounded execution for read tools. The
leave-balance definition accepts no actor or tenant arguments; a future HR
connector receives both from verified request context. No business connector
is enabled in chat yet, and write tools require the pending-action workflow.

## API reference

### Auth (`/auth`)

| Endpoint | Purpose |
|---|---|
| `POST /auth/signup` | Create a brand-new org (fails if the slug is taken — see [Multi-tenancy](#multi-tenancy-cognito-groups)) |
| `POST /auth/join` | Join an *existing* org via a validated invite token |
| `GET /auth/invite-preview` | Resolve a token to its org name, before submitting the join form |
| `POST /auth/confirm` | Confirm signup with the emailed code |
| `POST /auth/login` / `POST /auth/refresh` / `POST /auth/logout` | Session management (httpOnly cookies) |
| `GET /auth/me` | Current session's user/org/role |
| `GET /auth/demo` / `POST /auth/demo` | Whether the [public demo](#public-demo) is on / start a demo session |
| `POST /auth/forgot-password` / `POST /auth/reset-password` | Password reset |

### Chat (`/chat`, `/conversations`)

| Endpoint | Purpose |
|---|---|
| `POST /chat/query` | Ask a question — streams the answer via Server-Sent Events, persists to history |
| `GET /conversations` / `GET /conversations/{id}` / `DELETE /conversations/{id}` | Per-user chat history |

### Documents (`/documents`) — upload/delete/share are admin-only

| Endpoint | Purpose |
|---|---|
| `POST /documents/upload` | Upload a PDF, DOCX, XLSX or CSV to S3 (admin only) |
| `GET /documents` | List documents visible to the caller (all, for an admin; shared-with-me, for a member), with their indexing status |
| `DELETE /documents/{id}` | Delete a document and its earlier versions (admin only) |
| `GET/POST /documents/{id}/versions` | List earlier versions, or upload a new one (admin only) |
| `POST /documents/{id}/versions/{n}/restore`, `.../link` | Make an earlier version the newest again, or open it (admin only) |
| `POST /documents/{id}/link` | A 5-minute link to the original file, for anyone who may read it. A PDF opens at the page that contains the cited `excerpt` |
| `GET/PUT /documents/{id}/shares` | View/set exactly which members can access a document (admin only) |
| `POST /documents/sync-kb` | Trigger a Bedrock KB ingestion job (chunk + embed + index); admin only |
| `POST /documents/{id}/ingest` | Alternative path: index into the standalone OpenSearch pipeline |

#### Google Drive folders

With `GOOGLE_SERVICE_ACCOUNT_JSON`, an admin connects a Drive folder on the Upload page. PDF, Word and Google Docs files directly in it become documents. A changed file becomes a new version, and a removed file's document is deleted.

- **Access:** the app reads Drive as one read-only service account, so it stores no Google user's token. That account can open every organization's folder. So a folder's description must contain the organization's code, which only someone who can edit the folder can add. It is checked at every sync.
- **Deleting:** documents are deleted only after Drive returned the complete list of files. If the folder can't be read, or is suddenly empty, all documents stay.
- **Restarts:** each file's progress is in PostgreSQL, so an interrupted sync continues without duplicates. A claim on the folder's row keeps two servers from syncing it at once.

Setup: in Google Cloud, enable the Drive API, create a service account without any role, and create a JSON key for it.

#### Document versions

Uploading a new version keeps the document's ID and sharing. The Knowledge Base indexes everything in the documents bucket, so only the newest file stays there and earlier ones move to `S3_VERSIONS_BUCKET_NAME`.

- Each version has its own S3 key. The index holds the old text until the next sync, but the old key's `.metadata.json` is deleted, so the access check that runs on every search refuses that text at once.
- The document can't be searched until its new version is indexed, usually a few minutes. No answer is preferred to an outdated one.
- If a step fails, the document stays as it was. Of two admins replacing it at the same moment, one gets a 409.
- Restoring copies an earlier version to a new one, so history is never rewritten.
- A citation in an older chat opens the newest version, which may no longer contain the cited text.

### Tickets (`/tickets`)

Asking in chat ("create a ticket: my laptop won't start") saves a draft. Only its author can see it, and it becomes a ticket only when they confirm it, within 30 minutes.

| Endpoint | What it does |
|---|---|
| `GET /tickets/{id}` | The caller's own ticket or draft |
| `POST /tickets/{id}/confirm` | Creates the ticket. Safe to repeat: the ticket ID is the idempotency key |
| `POST /tickets/{id}/cancel` | Discards a draft |
| `GET /admin/tickets`, `POST /admin/tickets/{id}/resolve` | Org admins only |

### Test cases (`/admin`)

| Endpoint | What it does |
|---|---|
| `GET /admin/downvoted-answers` | Thumbs-down answers nobody has reviewed. Org admins only, like the rest |
| `POST /admin/downvoted-answers/{run_id}/dismiss` | Takes one off the list |
| `GET /admin/eval-cases`, `PUT/DELETE /admin/eval-cases/{run_id}` | The saved test cases. `DELETE` also undoes a dismissal |

### MCP (`/mcp`)

An [MCP](https://modelcontextprotocol.io) server, so AI tools can search the documents their user may read. The user creates a personal token under **Connect AI tools** in the account menu, then for example:

```bash
claude mcp add --transport http company-docs https://<api>/mcp --header "Authorization: Bearer <token>"
```

| Tool | What it does |
|---|---|
| `search_documents` | The best matching passages, through the same retrieval, access checks, rerank and redaction as the chat. No LLM call |
| `list_documents` | Names of the documents the user may read |

| Endpoint | Purpose |
|---|---|
| `POST /mcp` | The MCP endpoint (Streamable HTTP, protocol 2025-06-18 and 2025-11-25). Accepts only personal tokens, never the session cookie |
| `GET/POST /mcp/tokens`, `DELETE /mcp/tokens/{id}` | The caller's own tokens. A token is shown once, stored as a hash, and works for 90 days |

The user's role and status are read from Cognito on every call, so suspending someone also stops their tokens. Tools that only support OAuth, such as connectors on claude.ai, can't use these tokens.

### Admin (`/admin`) — all endpoints require the caller to be an org admin

| Endpoint | Purpose |
|---|---|
| `GET /admin/budget` | This month's LLM tokens used, the limit and the reset date |
| `GET /admin/stats` | Org-wide query count, cost, p50/p95 latency, error rate |
| `GET /admin/errors` | Recent failed queries, each linking to its LangSmith trace |
| `POST /admin/errors/{run_id}/retry` | Re-run a failed query as a smoke test (never writes to anyone's chat history) |
| `GET /admin/users` | Org members + per-member cost/query breakdown |
| `POST /admin/users/{sub}/suspend` / `unsuspend` | Disable/re-enable a member's account |
| `POST /admin/invites` | Generate (and, if SES is configured, email) an invite link |
