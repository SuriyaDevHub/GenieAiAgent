# Genie AI Support Service – Build Plan (industry grade, UAT + Prod)

| | |
|---|---|
| **Version** | 1.0 – plan only, no code yet |
| **Architecture** | Final v5 diagram ([`ARCHITECTURE_PROMPT.md`](ARCHITECTURE_PROMPT.md)) · [`TECHNICAL_WORKFLOW.md`](TECHNICAL_WORKFLOW.md) · [`DESKTOP_INTEGRATION.md`](DESKTOP_INTEGRATION.md) · [`GUARDRAILS.md`](GUARDRAILS.md) · [`DECISIONS.md`](DECISIONS.md) |
| **Stack** | Backend **Python 3.12 + FastAPI** · Frontend **Vite + React** · SQL Server · AWS S3 · FAISS · Windows Server |
| **Environments** | **UAT** and **PROD**, fully separated, same build promoted from UAT to PROD |

---

> **POC schedule:** the dated plan to 30 Jan 2027 is in [`POC_TIMELINE.md`](POC_TIMELINE.md); it supersedes the sprint plan below for the POC.

## 1. What we are building

| Part | Description |
|---|---|
| **AI Support Service (backend)** | Python services that run the v5 flows B, C, D, E, F: intake, parsing, masking, triage, decisions, verification, tickets, notifications, dependency monitoring, learning |
| **Support Console (UI)** | Vite + React web app for Prod Support, Genie L2, Genie admins and managers: incident review, outages, tickets, knowledge, cost, audit |
| **GenieGuard (desktop)** | C# companion (flows A, B1–B2, B6, C1–C2, D1, D7) – separate work stream, same repo, same release process |

---

## 2. Backend design

### 2.1 Technology choices

| Concern | Choice | Why |
|---|---|---|
| Language / runtime | Python 3.12 | Team ideation code is Python; FAISS, AI SDKs |
| API | **FastAPI** + Uvicorn | Typed, OpenAPI out of the box (generates the UI client) |
| Models / validation | Pydantic v2, pydantic-settings | One schema for API, S3 files, LLM JSON output |
| Database | SQL Server, **SQLAlchemy 2.0** + `pyodbc`, **Alembic** migrations | Existing DB; versioned schema per environment |
| Jobs / queue | **SQL Server tables** (job queue + outbox) | No new infrastructure (no Redis/RabbitMQ needed at this volume) |
| Scheduling | APScheduler in a worker, single leader via `sp_getapplock` | Probes, Jira sync, follow-ups, nightly index |
| AWS | boto3 | S3 intake / status / snapshots |
| Vector search | faiss-cpu + snapshots in S3 | Decision D-11 |
| AI platform | Thin `LlmClient` interface over the platform's API (`openai` SDK with custom base URL if OpenAI-compatible) + OpenAM token cache | Swap models without touching business logic |
| Jira / Graph / AD | httpx (Jira REST, PAT) · `msal` + Graph · `ldap3` | Standard, testable |
| Resilience | `tenacity` retries, timeouts on every call, circuit breaker per external system | Never hang, never hammer |
| Logging | `structlog` JSON logs, correlation id = `run_id` | Searchable, no raw values |
| Quality | ruff, mypy, pytest, bandit, pip-audit, lock file (`uv`/pip-tools) | CI gates |

### 2.2 Architecture style – clean / hexagonal

```
backend/src/genie_ai/
  domain/        # pure Python: Incident, Run, Outcome, Ticket, DependencyIncident,
                 # categories, state machine (lifecycle), signature, decision rules
  app/           # use cases: ingest_incident, triage, decide, verify_outcome,
                 # submit_ticket, sync_tickets, monitor_dependencies, learn
  adapters/      # s3_store, sql_repo, llm_client, embedder, faiss_index,
                 # jira_client, graph_mailer, teams_webhook, ldap_directory, masker
  api/           # FastAPI routers, auth, RBAC, DTOs (used by the UI)
  workers/       # intake_worker, scheduler_worker, outbox_worker
  config/        # settings per environment
  cli/           # build-index, eval-diagnosis, masking-report, replay-incident
```

Rules: the domain never imports adapters; every external call goes through an interface → unit
tests run without AWS / Jira / AI; masking and the leak gate sit **inside the adapters that send
data out**, so no code path can bypass them.

### 2.3 Processes (Windows services)

| Service | Runs | Scale |
|---|---|---|
| `genie-ai-api` | FastAPI: UI API, health, metrics | 1–2 Uvicorn workers |
| `genie-ai-intake` | Polls `incidents/incoming`, `outcome`, `submitted` (15–30 s) → pipeline | 1 |
| `genie-ai-scheduler` | Dependency probes, Jira sync, SLA watch, follow-ups, nightly index, retention | 1 (leader lock) |
| `genie-ai-outbox` | Sends Jira / email / Teams from the outbox table with retry + dead-letter | 1 |

Services run under **WinSW** (or NSSM) with a dedicated service account per environment.
**IIS** in front: TLS, authentication, hosts the built UI, reverse-proxies `/api` to Uvicorn.

### 2.4 Industry-grade patterns

| Pattern | Where |
|---|---|
| **Idempotency** | `run_id` / `incident_id` keys on every S3 read and DB write; re-processing is safe |
| **Transactional outbox** | Jira / mail / Teams actions written in the same DB transaction as the state change; `outbox` worker delivers them; dead-letter after N tries + alert |
| **State machine** | Lifecycle (TECHNICAL_WORKFLOW §16.3) enforced in the domain; invalid transitions rejected |
| **Optimistic concurrency** | `rowversion` on incidents (UI edits vs workers) |
| **Timeouts + circuit breakers** | AI platform, Jira, Graph, LDAP, S3 |
| **Budget guard** | Token budget checked before every LLM call; kill switch flag |
| **Feature flags** | Per environment and per bot: `llm_enabled`, `auto_rerun`, `ticket_auto_create`, `notify_users` |
| **Health** | `/health/live`, `/health/ready` (DB, S3, AI platform reachable) |
| **Observability** | JSON logs → corporate log platform; metrics (incidents, categories, tokens, latency, outbox backlog) via `/metrics` + SQL views for the dashboard; alerts to a Teams channel |
| **Data retention** | Scheduled purge per GUARDRAILS G1.6 |

### 2.5 API surface (v1, consumed by the UI)

| Area | Endpoints (examples) |
|---|---|
| Dashboard | `GET /api/v1/metrics/summary?from&to` |
| Incidents | `GET /incidents` (filters, paging) · `GET /incidents/{id}` · `PATCH /incidents/{id}` (category, answer) · `POST /incidents/{id}/approve` · `/close` · `/raise-ticket` · `POST /incidents/{id}/reveal` (audited, role-gated) |
| Review queue | `GET /reviews?type=ai_answer|root_cause` · `POST /reviews/{id}/decision` |
| Outages | `GET /dependencies` · `GET /dependency-incidents` · `POST /dependency-incidents` (declare) · `PATCH …/{id}` (ETA, message, close) |
| Tickets | `GET /tickets` · `GET /tickets/{key}` |
| Knowledge | `GET /answers` (verified cache, success rate) · `POST /answers/{id}/demote` · `GET /rules` · `POST /rules/test` (test a log against rules) |
| Cost | `GET /usage/tokens` · `PUT /settings/llm-enabled` (admin) |
| Admin / audit | `GET /audit` · `GET/PUT /feature-flags` · `GET /me` (roles) |

OpenAPI spec is the contract; the UI client is generated from it in CI.

---

## 3. UI plan – Support Console (Vite + React)

### 3.1 Who uses it and for what

| Role | Main jobs | Permissions |
|---|---|---|
| **Prod Support (L1)** | Review AI answers, approve verified fixes, declare/close outages, raise or close incidents | Reviewer |
| **Genie L2** | Investigate bot defects, see linked runs, approve root causes after resolution | Reviewer |
| **Genie admin** | Feature flags, kill switch, rules/dependency registry, budgets | Admin |
| **Managers** | KPIs, ticket avoidance, cost | Viewer |
| **Auditor / InfoSec** | Audit trail, reveal log, masking stats | Auditor |
| (Business users) | Not in the console – they use GenieGuard dialogs + email. Optional later: read-only status page |

### 3.2 Pages (information architecture)

| # | Page | Content | Key actions |
|---|---|---|---|
| 1 | **Overview dashboard** | Today / 7 days: failures, % non-bot issues, auto-resolved, verified fixes, tickets raised vs avoided, open outages, avg time-to-answer, token spend vs budget; trend charts by category and bot | Drill into lists |
| 2 | **Incidents** | Table with filters (bot, category, state, source, date, attended/unattended), SLA chips, search by run id / ticket key | Open detail, bulk close |
| 3 | **Incident detail** | Lifecycle timeline (Detected → … → Verified), masked log viewer with error highlighted, parsed stack trace, breadcrumbs, failed step + write-step flag, diagnosis (source, confidence, category), similar past tickets, linked runs (parent / reruns and outcomes), notifications sent, Jira link | Edit answer/category, **Approve as verified**, raise ticket, close, Reveal (audited) |
| 4 | **Review queue** | Two tabs: *AI answers to verify* and *Resolved tickets – approve root cause*; side-by-side AI suggestion vs editable final answer | Approve / edit / reject → feeds cache + index |
| 5 | **Outages** | Dependency board (green/amber/red, last probe, latency), open dependency incidents with affected runs/users, timeline | Declare outage, set ETA & user message, close |
| 6 | **Tickets** | Jira-linked tickets, status, SLA timer, reopen count, affected users | Open in Jira |
| 7 | **Knowledge** | Verified answers with success rate and usage, rules (read-only in POC) with "test a log" console, FAISS index version | Demote answer, re-index (admin) |
| 8 | **Cost & usage** | Tokens/day by bot and model, cost, budget %, zero-token ratio | Kill switch (admin, confirm + audit) |
| 9 | **Admin** | Feature flags per bot/env, dependency registry, environment banner | Toggle flags (audited) |
| 10 | **Audit** | Every state change, approval, reveal, flag change | Export CSV |

Incident detail wireframe:

```
┌ INC-000123  IM_PROD  ● ENVIRONMENT  source: rule  conf 0.92        [Approve] [Raise ticket] [Close] ┐
│ Timeline: Detected 02:17 → Diagnosed 02:18 → Fix suggested → Rerun 02:31 → ✔ Verified 02:33          │
├───────────────────────────────┬──────────────────────────────────────────────────────────────────────┤
│ Answer shown to user (editable)│ Masked log  [errors only ▾]                                          │
│  Title / message / steps       │ 02:17:48 [INFO] Checking duplicate for <SEDOL_1>                     │
│  Category ▾   Rerun safe ☑     │ 02:17:59 [ERROR] AutomationException: Couldn't find window …         │
├───────────────────────────────┤   at Others.DuplicateCheckIcon.RunDuplicateCheck … line 382          │
│ Similar tickets: GEN-101 0.88  │ Breadcrumbs · Stack trace · Linked runs · Notifications · Audit tabs │
└───────────────────────────────┴──────────────────────────────────────────────────────────────────────┘
```

### 3.3 Frontend technology

| Concern | Choice | Why |
|---|---|---|
| Build | **Vite** | Fast dev server and builds |
| Language | **React 18 + TypeScript (TSX)** – recommended over plain JSX | Types generated from the API; fewer runtime bugs. Plain JSX also works if the team prefers |
| UI kit | **Fluent UI React v9** | Microsoft 365 look the users know, accessible, data grid, dark mode |
| Routing | React Router | Standard |
| Server state | **TanStack Query** (polling every 15–30 s on live pages) | Caching, retries, background refresh; SSE later if needed |
| Tables | Fluent DataGrid / TanStack Table | Large lists, sorting, filters |
| Charts | Recharts | Simple dashboards |
| Forms | React Hook Form + Zod | Validated edits of answers / outages |
| API client | Generated from FastAPI OpenAPI (`openapi-typescript`) | Backend and UI never drift |
| Auth | **MSAL React (Entra ID SSO)** – or Windows Integrated Auth via IIS | See decision U1 |
| Testing | Vitest + React Testing Library; **Playwright** end-to-end | CI gates |
| Lint / format | ESLint + Prettier | Consistency |

Frontend structure (feature-based):

```
frontend/src/
  app/          # providers (auth, query client, theme), router, layout, role guards
  api/          # generated client + query hooks
  features/
    dashboard/ incidents/ reviews/ outages/ tickets/ knowledge/ usage/ admin/ audit/
  components/   # LogViewer, Timeline, CategoryBadge, ConfidenceChip, SlaChip, ConfirmDialog
  lib/          # formatting, masking helpers (display only)
```

### 3.4 UI principles

- **Masked by default.** Raw values only through Reveal (role-gated, reason required, audited, time-limited).
- **Role-based actions.** Buttons hidden/disabled by role; the API enforces the same rules (UI is never the only check).
- **Every change audited** and confirmed when it affects users (outage message, kill switch).
- **Environment banner**: a coloured bar "UAT" on every UAT page; none in PROD.
- **Build once, configure at runtime**: the UI reads `/config.json` (API URL, auth client id, environment name) served by IIS, so the **same build** is promoted from UAT to PROD.
- Accessibility WCAG 2.1 AA, keyboard navigation, light/dark theme.
- Same-origin hosting (UI and `/api` behind one IIS site) → no CORS; strict Content-Security-Policy.

### 3.5 UI delivery order

1. Shell: login, layout, role guards, environment banner, `/me`.
2. Incidents list + detail (read-only) – most used.
3. Review queue + approve/edit actions.
4. Outages board + declare/close.
5. Overview dashboard + Cost & usage.
6. Tickets, Knowledge, Admin, Audit.

---

## 4. UAT and PROD environments

### 4.1 Isolation

| Resource | UAT | PROD |
|---|---|---|
| Server | Windows Server – UAT (separate VM recommended) | Windows Server – PROD |
| Service accounts | `svc-genieai-uat` | `svc-genieai-prd` |
| SQL | Database `genie_ai_uat` | Database `genie_ai_prod` |
| S3 | Bucket or top-level prefix `uat/` with its own IAM policy | `prod/` (or own bucket) |
| GenieGuard config | UAT `guard.json` → UAT S3 prefix, delivered via the Genie Server **UAT task channel** | PROD channel |
| AI platform | UAT key + small budget | PROD key + PROD budget |
| Jira | gojira **test project** | Genie L2 project |
| Email / Teams | **Allow-list only** (test mailbox / test channel) – UAT can never email real users | Real users, support mailbox, Prod Support channel |
| Entra ID app / roles | UAT app registration, UAT groups | PROD app registration, PROD groups |
| FAISS index | Built from masked sample data | Built from full masked Jira export |
| Feature flags | Everything on for testing | Enabled per bot gradually |

Same code, same artefacts; only configuration and secrets differ (`GENIE_ENV=uat|prod`, settings loaded
from environment variables + Windows Credential Manager / vault). A startup check refuses to run if
the environment name, database name and S3 prefix don't match (prevents UAT pointing at PROD).

### 4.2 Test data in UAT

Synthetic Genie logs (fake identifiers) + replayed **masked** production incidents. Real production
logs in UAT only with InfoSec approval (question U6).

### 4.3 CI/CD and promotion

```
commit → CI: lint, type-check, unit tests, masking/leak-gate tests, security scans, build
       → artefacts (versioned once): backend wheel + lock, frontend dist, GenieGuard.exe (signed), config bundle
       → deploy UAT (automatic): Alembic migrate → services restart → smoke + Playwright e2e
       → UAT sign-off (Prod Support + Genie lead)
       → approval gate → deploy PROD (same artefacts): migrate → blue/green release folder switch → smoke
       → rollback = switch back to the previous release folder (+ down-migration only if safe)
```

- Release folders `D:\genie-ai\releases\<version>` with a `current` junction → instant switch / rollback.
- Database migrations are backward compatible (expand → migrate → contract).
- Semantic versioning; release notes generated from commits.
- CI tool: whatever the organisation uses (Azure DevOps / Jenkins / GitHub Actions) – question U4.

---

## 5. Security checklist (build-time)

- Entra ID SSO / Windows auth, RBAC on every endpoint, session timeout.
- TLS on IIS; internal network only; HSTS, CSP, secure cookies.
- Secrets: never in Git / config files; per-environment credentials; rotation documented.
- Masking + leak gate unit and golden-corpus tests in CI (fail the build on any leak).
- Prompt-injection test cases in CI (GUARDRAILS G2.1).
- Dependency and container/package scanning (pip-audit, npm audit), SBOM per release.
- Audit trail immutable (insert-only table, no update/delete permission for the app account).

---

## 6. Delivery plan (2-week sprints)

Team assumption: 2 Python developers, 1 React developer, 1 C# developer (GenieGuard), part-time Prod Support SME, InfoSec reviewer.

| Sprint | Backend | UI | GenieGuard / Platform |
|---|---|---|---|
| **0** (foundation) | Repo, monorepo layout, CI pipeline, settings, SQL schema v1 + Alembic, logging, health | Vite + React + TS scaffold, Fluent UI, auth (MSAL), layout, env banner, `/me` | UAT server, SQL DBs, S3 prefixes + IAM, Entra app registrations, service accounts, AI platform keys |
| **1** | Intake worker, parser, masking + leak gate, golden corpus tests | Incidents list + detail (read-only) | GenieGuard: launch, log tail, detection, incident upload (UAT) |
| **2** | Triage chain (dependency, cache, rules, FAISS, LLM client + budget), decision engine, status writer | Review queue (approve/edit) | Result poller + dialog, pre-flight check |
| **3** | Verification (outcome), outbox, Jira + Graph + LDAP + Teams adapters, ticket dedup | Tickets page, incident actions (raise/close) | Rerun logic (write-step markers), outcome reporter, ticket submit |
| **4** | Dependency monitor (probes, correlation, outage lifecycle), Ticket Tracker + SLA watch | Outages board, dashboard v1 | Pending-incident tracker, ticket banner, unattended mode |
| **5** | Learning loop (verified cache, re-index, snapshots), retention, metrics, alerts | Knowledge, Cost & usage, Admin flags, Audit, Reveal | Code signing, kill switch, packaging in task channel |
| **6** | Hardening: performance, failure-injection tests, security review, GUARDRAILS sign-off | Accessibility + e2e suite, UX fixes from UAT | UAT with pilot users (shadow mode) |
| **7** | PROD deployment, shadow → live pilot (~10 users), metrics report | PROD release | Pilot rollout, go/no-go |

---

## 7. Decisions needed before Sprint 0

| ID | Question | Recommendation |
|---|---|---|
| U1 | UI login: **Entra ID SSO (MSAL)** or Windows Integrated Auth through IIS? | Entra ID – an app registration is needed anyway for Graph mail; roles from Entra groups |
| U2 | TypeScript or plain JSX for the React app? | TypeScript (TSX) |
| U3 | UI kit: Fluent UI v9 (Microsoft look) or MUI / company design system? | Fluent UI v9, unless a company design system exists |
| U4 | CI/CD tool and artefact store (Azure DevOps, Jenkins, GitHub Actions, Nexus/Artifactory)? | Use the organisation's standard |
| U5 | Separate Windows Server VMs for UAT and PROD? | Yes |
| U6 | May replayed (masked) production logs be used in UAT? | Masked only, with InfoSec approval |
| U7 | Separate S3 bucket per environment or prefixes in one bucket? | Separate bucket if allowed; otherwise prefixes with separate IAM policies |
| U8 | Is IIS allowed as reverse proxy on the servers? Python as Windows services (WinSW)? | Yes / yes |
| U9 | Corporate logging / monitoring platform (Splunk, ELK, AppDynamics, Azure Monitor)? | Ship JSON logs there |
| U10 | Which AD / Entra groups map to roles Viewer, Reviewer, Admin, Auditor? | One group per role per environment |
| U11 | Is a read-only status page for business users wanted in phase 1? | Later – GenieGuard + email cover users first |
