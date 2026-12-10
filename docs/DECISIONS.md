# Genie AI Agent – Decisions Log

Answers from the clarification rounds and what they change in the design.
Question IDs refer to [`POC_PREREQUISITES.md`](POC_PREREQUISITES.md).

---

## Round 1 (2026-12-10)

### Facts confirmed

| Topic | Answer | IDs |
|---|---|---|
| Wrapper | Our team owns it and can change it to start GenieGuard | M1 |
| Deployment | GenieGuard + config can ship in the same task download | M2 |
| Local log | Written line by line in the task folder on C: | M3 |
| S3 upload | Only at the end of a run. **A stuck bot's log never reaches S3** | A1, A2 |
| Exit code | Non-zero on failure | M4 |
| Frozen window | Automation runs on the WinForms UI thread | A3 |
| Desktop OS | Windows 11 (bot .NET version still to check) | M7 |
| Concurrency | Several different tasks at once, never the same task twice | M13 |
| S3 credentials | Keys fetched from the Genie server using a passkey | M5 |
| User identity | User id and name are in the log | C1 |
| Run mode | Both attended and unattended runs | A11 |
| Rerun | Automatic rerun wanted | C5 |
| Stopping a stuck bot | OK – exit the process, restart after diagnosis | M9 |
| Pilot volume | ~10 users, ~5 failures per day | L1, B2 |
| Jira | Test project in "gojira" can be used | G2 |
| Models | GPT model(s) + text-embedding small / large | E1 |
| Central host | Windows Server | K1 |
| Storage available | SQL database + S3; no vector DB | new |

### Design decisions

**D-01 GenieGuard is required, not optional.**
Stuck runs never upload to S3 (A1), so the S3 log poller alone would miss exactly the failures
users complain about. GenieGuard tails the local log, detects failure, and uploads the incident
package itself. The S3 poller stays only as a fallback for machines without GenieGuard.

**D-02 Failure signals.** Non-zero exit code (M4) + `[ERROR]` lines in the local log (M3) +
hang detection. Because the automation runs on the UI thread (A3), a stuck automation step
makes the window "Not Responding", so `Process.Responding == false` is a reliable hang signal.
Recommendation for the Genie backlog (not a POC dependency): move automation off the UI thread.

**D-03 One GenieGuard per task.** Different tasks can run in parallel (M13), so each wrapper
launch starts its own GenieGuard with its own `run_id`; dialogs always name the bot. A lock file
per task in `%LOCALAPPDATA%\GenieGuard` prevents two guards on the same task.

**D-04 GenieGuard target framework: .NET Framework 4.8** – built into Windows 11, nothing to
install, works whatever the bots use. Revisit if the bots are on .NET 8.

**D-05 S3 access for GenieGuard** reuses the existing mechanism (keys from the Genie server via
passkey). It writes only to `incidents/incoming/` and `incidents/submitted/` and reads
`incidents/status/<run_id>.json`. Ask whether a separately scoped key can be issued (round 2).

**D-06 Automatic rerun (C5, M9) – policy:**

| Condition | Attended run | Unattended run |
|---|---|---|
| Verified diagnosis (rule or approved answer) **and** `rerun_safe` | Dialog with countdown: "Rerunning in 30 s – [Rerun now] [Cancel] [Raise ticket]" | Rerun automatically |
| Diagnosis from history (FAISS) or AI only | Offer Rerun button, no auto-rerun | No auto-rerun → incident + email |
| Same signature again after the rerun | Stop, raise ticket | Stop, raise ticket |

Limits: max 1 automatic rerun per run; short wait before rerun (default 60 s, per bot in
`guard.json`); a stuck bot is stopped (process tree) before rerun. Every rerun is audited and
linked to the original `run_id`. Whether reruns are safe after partial processing is still to
confirm (round 2).

**D-07 Unattended runs.** No one is there to click, so GenieGuard needs to know the mode
(wrapper flag `--unattended` or detected from the scheduler – round 2). Unattended: stop stuck
bots after the timeout without asking, apply D-06, and notify the user by email.

**D-08 User identity.** `user_id` and user name are read from the log / Windows session by
GenieGuard and sent in `meta.json` for routing only. The user **name is PII**: masked in
everything that goes to the LLM, the embedding model and shared reports.

**D-09 Volume and cost.** ~5 failures/day: even if every failure needed the LLM, that is
about 10k tokens/day. Cost risk is low for the pilot; keep the caches and budgets anyway so the
design scales to all bots. Start with a small daily budget (e.g. 100k tokens).

**D-10 Embedding model: text-embedding small (1,536 dimensions)** – matches the ideation config,
cheaper than large, and good enough for a few thousand short ticket texts. Move to large only
if retrieval accuracy in Phase 3 is below target.

**D-11 Storage: SQL database + FAISS file persisted in S3 – yes, this works.**

| Data | Where |
|---|---|
| Incidents, runs, signatures cache, audit, token usage, ticket metadata | **SQL database** (own schema, e.g. `genie_ai`) – replaces SQLite in the plan |
| FAISS index (`.faiss`) | Local disk on the Windows Server for fast search |
| FAISS backup / versions | **S3**: `faiss/v<N>/index.faiss` + `manifest.json` (version, embedding model, dimension, ticket count, checksum) |

Rules: only the central service writes the index (single writer); after every rebuild it uploads
a new version to S3 and records it in SQL; at start-up, if the local copy is missing or older, it
downloads the latest version from S3. Vectors are keyed by the SQL ticket id, so the text and
metadata live in SQL and only vectors live in FAISS. Only masked text is ever embedded.
At this scale (thousands of vectors) search takes milliseconds; a vector DB is not needed for
the POC. If the SQL database is **SQL Server 2025 / Azure SQL** (native `VECTOR` type), the
vectors could live in SQL instead – to confirm in round 2.

**D-12 Central service on Windows Server:** Python service (faiss-cpu has Windows wheels),
run as a Windows service (NSSM or Task Scheduler at start-up), review UI on an internal port.

### Still open from round 1
- Bot .NET version (M7) · exact S3 key layout (B1) · second pilot bot (L1) · Jira export
  size and quality (F1, F2) · exact GPT model, price and budget (E1, E2, E4).

---

## Round 2 (2026-12-10)

### Facts confirmed

| Topic | Answer | IDs |
|---|---|---|
| Rerun behaviour | Bot always **starts fresh**; it does not skip items already processed | J1, J2 |
| Unattended detection | Our choice – "whatever is best and acceptable" | A11 |
| Unattended notification | Both the bot's user and Prod Support | A11 |
| User id | Windows AD login = employee number | C1 |
| S3 key for GenieGuard | A key limited to `incidents/` can be provided | M5 |
| Code signing | Not required for every exe | M8 |
| Masking scope | Everything that counts as PII (plus the business identifiers already listed) | D1 |
| AI platform | Approved for masked data; **it keeps prompts** | D2, E7 |
| Jira content | Real failing ISIN wanted in the ticket | D3 |
| AI advice to users | Allowed, labelled "not verified" | M12 |
| Security | Guardrails must be in place before the pilot | D8 |
| LLM price | Input $1 / 1M tokens · output $1.2 / 1M tokens | E2 |
| SQL | Own database/schema OK; server version unknown | new |
| Jira auth | Service account + Personal Access Token | G1 |
| Windows Server | Python + packages allowed; Windows service OK; reviewers can open a web page | K3, K4 |
| Email / Teams | Microsoft 365 allowed; Teams allowed | H1, C2 |

### Design decisions

**D-13 Rerun safety by step (replaces the "rerun_safe" flag in D-06).**
Because the bot restarts from the beginning, a rerun is only safe if the failed run had **not yet
written anything** to the target system. Each bot's `guard.json` lists the log messages that
mark a **write step**:

```json
"write_step_markers": ["Creating asset", "Saving record", "Submitting request"]
```

GenieGuard checks the local log of the failed run:
- No write marker reached (e.g. the IM PROD sample failed in *Duplicate check*, which only reads) → **auto-rerun allowed** under D-06.
- A write marker was reached → **no auto-rerun**; the dialog says which step was reached and the ticket asks L2 to check for partial records first.

The markers per bot come from the Genie team (round 3). Until a bot has markers, it gets **no** auto-rerun.

**D-14 Detecting unattended runs (two layers).**
1. The wrapper passes `--mode unattended` when the task is started by a scheduler / service account, otherwise `--mode attended`.
2. Fallback: if an attended dialog gets no answer within 2 minutes (or no interactive desktop session exists), GenieGuard switches to unattended behaviour.

**D-15 Notifications.**

| Event | Bot user | Prod Support |
|---|---|---|
| Attended failure | GenieGuard dialog (+ email if a ticket is raised) | Ticket in Jira L2 queue / Teams post if escalated |
| Unattended failure | Email: what happened, what was done (auto-rerun or ticket) | Email to Genie Support Mailbox + Teams channel post |
| Auto-rerun succeeded | Short email / dialog "fixed by rerun" | Daily summary only |
| Ticket resolved | Email | – |

Email via **Microsoft Graph `sendMail`** from the Genie Support shared mailbox (needs an Entra ID
app registration with `Mail.Send` limited to that mailbox by an application access policy).
Teams via a **Workflows (Power Automate) webhook** into a Prod Support channel – no app registration needed.
User email is looked up in **Active Directory** from the employee number (LDAP query from the Windows Server).

**D-16 What is masked where.**

| Data | LLM / embeddings | Jira ticket | Email to user | GenieGuard dialog | Teams / reports |
|---|---|---|---|---|---|
| Business identifiers of the failed items (ISIN, SEDOL, CUSIP, trade id, account no.) | Masked | **Real** (failed items only) | Real (own run) | Real (own run) | Masked |
| Employee number / AD login, user name | Masked | Reporter field only | – | – | Masked |
| App login ids, secrets, connection strings | Masked | Masked | Masked | Masked | Masked |
| Emails, phones, hosts, IPs, file names, other PII | Masked | Masked | Masked | Masked | Masked |

How real values get back into Jira without storing them: at ticket creation the central service
re-reads the raw incident package from S3 (`incidents/incoming/<run_id>/`), applies the same
deterministic masking to rebuild the placeholder → value map in memory, replaces only the
allowed types (`JIRA_UNMASK_TYPES=ISIN,SEDOL,CUSIP,TRADE_ID,ACCOUNT`) and discards the map.
The LLM **never** sees real values, and the platform keeping prompts (E7) therefore only ever keeps masked text.

**D-17 Cost.** At $1 / 1M input and $1.2 / 1M output, one LLM diagnosis (≈ 2k in + 600 out)
costs about **$0.003**. Pilot (5 failures/day) ≈ **$0.015/day**, under $1/month even if every
failure used the LLM. One-time index build ≈ 1.5M embedding tokens (embedding price to confirm).
Proposed caps: 3k tokens per incident, **200k tokens/day (≈ $0.25)**, alert at 80 %, kill switch.
Cost is not a blocker; the caps protect against loops and misuse.

**D-18 Storage.** SQL Server (version to confirm) with its own `genie_ai` schema; FAISS on the
server disk with versions in S3 (D-11). Python connects with `pyodbc` + Windows authentication
(service account) – no SQL password in config.

**D-19 Guardrails** are defined in [`GUARDRAILS.md`](GUARDRAILS.md) and are an exit criterion before the pilot.

**D-20 AI platform authentication (2026-12-10).** The platform is OpenAI-compatible. Each call needs a token from
the **DSP Auth token service**, requested with the **use case id**, the **subscribed model name**, the **service
account user id** and its **key**, after a separate **OpenAM login** with the service account. The service keeps one
cached token per model (embedding model and GPT model), refreshes it before expiry or on a 401, and logs in to OpenAM
again if the DSP service rejects the session. The OpenAM password and DSP key are service secrets, never in files
or Git; error messages never include them. Implemented as `GENIE_AI_AUTH_MODE=openam_dsp` (`backend/src/genie_ai/ai_auth.py`).

### Still open after round 2
- Write-step markers per bot (D-13) · client names / fund codes / amounts – mask or not (D1) ·
  exact GPT model name and embedding price · SQL Server version · Entra ID app registration owner (Graph) ·
  second pilot bot · Jira export size · bot .NET version.
