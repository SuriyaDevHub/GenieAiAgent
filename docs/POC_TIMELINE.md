# POC Timeline – deadline 30 January 2027

Approved scope: the POC must be complete on or before **Sat 30 Jan 2027**, so the working deadline is **Fri 29 Jan 2027**
(demo and go/no-go). That gives about 6 working weeks with the Christmas break (25 Dec – 1 Jan) removed.

This replaces the 8-sprint schedule in `BUILD_PLAN.md` §8 for the POC. The industry-grade items listed in §4 below
move to the post-POC phase.

## 1. Inputs now available

| Input | Status | Used for |
|---|---|---|
| Updated bot logs for **one task** (Genie team) | Available – needs a sample to tune the parser | Log Lab, masking test corpus, write-step markers, rules |
| **Reference Jira** export | Available | Knowledge base: preprocessing → embeddings → FAISS index |
| AI platform: GPT + text-embedding small/large | Available | Embeddings now; diagnosis from week 3 |
| Windows Server, SQL Server, S3, gojira test project, Microsoft 365 | Available | UAT from week 2 |

## 2. Week-by-week plan

| Week | Dates | Deliverables | Exit check |
|---|---|---|---|
| **W1** | Thu 10 – Fri 18 Dec | ✅ **Built:** backend foundation (config, SQL models, audit), PII masking + leak gate, Genie log parser, Jira CSV import + preprocessing, embedding client (OpenAI / Azure / OpenAM auth), FAISS index with versions, search, **web UI: Log Lab, Jira imports, KB documents, Embeddings & index, Search test, Audit log**. Still to do this week: run the updated task logs through Log Lab and fix the parser/masking gaps; load the real Jira export in **UAT**; agree write-step markers for the pilot task | Real Jira export processed with 0 leak-gate findings; masking reviewed on 20 real tickets |
| **W2** | Mon 21 – Thu 24 Dec (short) | Switch to the **AI platform embedding model** and build index v1 in UAT; search-quality check: 30 recent incidents → is the right past ticket in the top 3?; tune thresholds (0.75 / 0.85); seed the **known-error rules** from the top Jira clusters; SQL Server + Windows service deployment to UAT (step by step: `DEPLOY_UAT_WINDOWS.md`) | Top-3 hit rate ≥ 70 %; embedding cost recorded in the index version |
| — | 25 Dec – 1 Jan | Holiday break | |
| **W3** | Mon 4 – Fri 8 Jan | **Triage engine**: outage check → cache → rules → FAISS → one masked GPT call (JSON output, token cap); **S3 intake** poller (`incidents/incoming`) + log poller fallback; decision written to `incidents/status`; **Incidents** page and token/cost metering in the UI | Replay of 30 historical logs: category correct ≥ 80 %, avg ≤ 2.5k tokens per LLM call |
| **W4** | Mon 11 – Fri 15 Jan | ✅ **Built early (10 Dec):** GenieGuard (C#, 17 tests), fix verification from outcome files, ticket submissions, auto-ticket for unattended runs, **Review queue** page with review / Jira key / close, accuracy + fix-rate metrics – see `GENIEGUARD.md`. Remaining in W4: wrapper change, S3-key endpoint, UAT test script. Original scope: **GenieGuard MVP** (C#, parallel track since W2): launch & monitor, hang detection, upload, result dialog, safe auto-rerun; **Review queue** page; user-confirmed template; outcome file + Resolution Verifier | End-to-end in UAT for the pilot task: failure → answer on the user's screen < 60 s |
| **W5** | Mon 18 – Fri 22 Jan | ✅ **Built early (11 Dec):** Jira ticket creation with duplicate linking and retry-safe create, status sync (picked up / resolved → users emailed), Microsoft 365 email outbox with UAT allow-list, employee-number → email lookup, outage and unattended-run emails, **Notifications** and **Integrations** pages – see `INTEGRATIONS.md`. Dashboard page built 11 Dec: the six success measures against targets, daily answers by source, whose problem it was, tickets kept out of the bot queue, fix-on-rerun, outages, repeat errors. Remaining: Entra app + Jira service account in UAT. Original scope: Jira (gojira) ticket creation + duplicate linking; Graph email to user + Prod Support (UAT allow-list); manual outage declaration + status file; **Dashboard** page; guardrails checklist (`GUARDRAILS.md`) signed off; PROD deployment | Guardrails signed; PROD smoke test passes |
| **W6** | Mon 25 – Fri 29 Jan | ✅ **Prepared (11 Dec):** shadow / live mode and kill switches (Pilot control page, GenieGuard honours shadow), readiness checks + go-live sign-offs, daily pilot report email, incidents CSV, `PILOT_RUNBOOK.md`. **Pilot** with the 10 users on the one task: 2 days shadow (agent drafts, nobody acts on it), then live; daily review of answers; metrics pack; **demo + go/no-go on Fri 29 Jan** | Metrics in §3 collected for ≥ 3 pilot days |

### Parallel tracks
- **GenieGuard (C#)**: starts W2 once the S3 file contract (`TECHNICAL_WORKFLOW.md`) is frozen; ready for UAT in W4.
- **InfoSec**: masking evidence from W1 (Log Lab + KB stats) goes to InfoSec in W2 so sign-off is not on the critical path.

## 3. POC success measures (reported on 29 Jan)

| Measure | Target |
|---|---|
| Failures answered automatically (rule / cache / similar ticket / AI) | ≥ 70 % |
| Correct category (judged by Prod Support) | ≥ 80 % |
| Failures that were not bot defects and did **not** become a bot ticket | ≥ 60 % of those cases |
| Time from failure to answer on screen | < 60 s |
| Average AI cost per failure | < $0.005 |
| PII leaks to the AI platform | 0 |

## 4. Deferred until after the POC
Entra ID single sign-on (POC uses the Windows login of the server/IIS), Alembic migrations (POC creates tables
directly), blue/green deployments, Teams notifications (email only), the automatic outage probes for every dependency
(manual declaration only in the POC), and onboarding more bots.

## 5. What is built so far (W1)

### Backend (`backend/`)
| Module | What it does |
|---|---|
| `masking/` | Layered PII masking (secrets → labelled values → checksum-validated ISIN/SEDOL/CUSIP → patterns), consistent placeholders `<ISIN_1>`, fail-closed leak gate |
| `parsing/` | Genie log parser (multi-line stack traces, runs, versions, breadcrumbs, write-step detection), .NET exception extraction, stable error signatures (keep HTTP status codes) |
| `kb/jira_import.py` | Reads any Jira CSV export (delimiter sniffing, repeated "Comment" columns), suggests a column mapping |
| `kb/preprocess.py` | Cleans Jira markup, builds a compact ~300-token document (Summary / Error / Where / Root cause / Resolution), masks it, applies inclusion filters, leak-gate checks it |
| `kb/embeddings.py` | AI-platform embedding client: OpenAI or Azure style, static key or OpenAM token, batching, retries, leak gate on every input |
| `kb/vector_index.py` | FAISS (inner product on normalised vectors), versioned folders with checksum |
| `kb/service.py` | Import → process (background job) → cost estimate → build (embedding cache: unchanged tickets are never re-embedded) → activate/rollback → search |
| `api/` | FastAPI `/api/v1`: health, meta, lab, kb, jobs, audit; serves the built UI |

### Web UI (`frontend/`)
| Page | Purpose |
|---|---|
| **Log Lab** | Paste/upload a bot log: masked view, runs, grouped errors, signature, breadcrumbs, write-step / rerun-safety flag, leak-gate result |
| **Jira imports** | Upload CSV → map columns → masked preview → process; stats (included/excluded and why, masked values, token estimate) |
| **KB documents** | Browse masked documents, include/exclude individual tickets |
| **Embeddings & index** | Cost estimate before building, build new version, version history with tokens and cost, activate/rollback |
| **Search test** | Paste an error → masked query → top matches with high / similar / low bands |
| **Audit log** | Who imported, processed, built and activated what |

## 5b. W3 progress – triage engine and S3 intake (built early, 10 Dec)

| Piece | What it does |
|---|---|
| `storage.py` | S3 mailbox (`S3Store`, env prefix, server-side encryption, ranged reads of large logs) and a local-folder twin for dev |
| `intake/poller.py` | Polls `incidents/incoming/<run_id>/` (meta.json last = upload complete) and, optionally, the end-of-run `logs/` folder; idempotent, retries a failed upload 3 times |
| `intake/processor.py` | Mask → parse → triage → store run + incident → write `incidents/status/<run_id>.json` and `status/dependencies.json` |
| `triage/engine.py` | Decision order: outage → verified answer → rule → similar ticket → one GPT call → UNKNOWN; rerun and ticket decided by rules only |
| `triage/llm.py` | One masked GPT call: untrusted-data prompt, JSON schema, leak check on input and output, input/output token caps, daily cap |
| `config/rules.yaml` | 10 starter rules (API 5xx, connection, login, file locked/missing, input columns/format, window not found, hang, null reference) |
| `config/dependencies.yaml` | ICON and Pricing API as examples – to be filled in with the Genie team (N1) |
| Web UI | **Incidents** (list, detail with "what the user sees", evidence, approve as verified answer), **Replay logs**, **Systems & outages** (declare / recover), **Intake & AI cost** (poll now, token cap, answers by source, rules) |

Exit check for W3 still to run on real data: replay 30 historical logs of the pilot task (category correct ≥ 80 %).

## 6. Needed from the team this week
1. A **sample of the updated log** for the pilot task (with fake identifiers, or run it through Log Lab on the server
   and share only the masked output).
2. The **Jira CSV column names** of the reference export, so the default mapping matches.
3. 30 **historical failed logs** of the pilot task (for the W3 replay check) and the **systems/APIs it calls** (N1).
4. The **write-step messages** for the pilot task (the log lines that mean records are being created in ICON).
5. ~~Embedding endpoint style and auth~~ – **answered:** OpenAI-compatible; OpenAM login first, then the DSP Auth token
   service (use case id + subscribed model name + service account user id + key) issues a token per model. Built as
   auth mode `openam_dsp` with a **Test AI platform connection** button. Still needed: the DSP request/response field
   names (a sample request with secrets blanked) and the **embedding price** per 1M tokens.
