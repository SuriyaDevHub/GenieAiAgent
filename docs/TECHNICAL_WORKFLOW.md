# Genie AI L1 Support Agent – Technical Workflow

| | |
|---|---|
| **Version** | 1.0 – consolidated design for the POC |
| **Status** | Draft for review |
| **Builds on** | [`POC_PLAN.md`](POC_PLAN.md) · [`DESKTOP_INTEGRATION.md`](DESKTOP_INTEGRATION.md) · [`DECISIONS.md`](DECISIONS.md) (D-01 – D-19) · [`GUARDRAILS.md`](GUARDRAILS.md) · [`POC_PREREQUISITES.md`](POC_PREREQUISITES.md) |
| **New in this document** | Separating **bot defects** from **non-bot issues** (API / application downtime, user-machine, access, data problems), dependency monitoring, outage correlation, pre-flight checks, and business-friendly user messages |

---

## 1. Why this matters – most "bot issues" are not bot issues

Genie users are mostly **business operations** staff. When a run fails, they see "the bot failed" and
raise it as a bot issue – even when the real cause is that an API, ICON, the network or their own
machine had a problem. Those tickets cost L1/L2 time, and the user still waits.

The agent's first job is therefore to answer: **"Whose problem is this, and what should the user do now?"**

### 1.1 Failure categories

| Category | Typical examples | Who fixes it | What the user should do | Genie L2 ticket? |
|---|---|---|---|---|
| **EXTERNAL_DEPENDENCY** | REST API down (HTTP 5xx, 503, timeout, connection refused), ICON / target app down, SSO / auth service down, network / VPN, S3 unavailable | Owning team of that system | Wait; rerun when it's back (or the agent reruns) | **No** – linked to one dependency incident |
| **ENVIRONMENT** (user machine) | Pop-up / modal in front of the window, screen locked / RDP minimised, Excel file left open, target app not started or wrong version, disk full | User (with guided steps) | Follow the 2–3 steps shown, rerun | No (unless it repeats) |
| **ACCESS** | Expired password, locked account, missing role in ICON, login rejected | User / access team | Reset password / request access (link shown) | No |
| **DATA / INPUT** | Wrong input file, missing columns, invalid values, duplicate request | User / business | Fix input as described, rerun | No |
| **BOT_DEFECT** | Unhandled exception in Genie code, UI changed after a target-app upgrade (window title / control id changed), logic error | Genie team | Nothing – ticket raised for them | **Yes** |
| **UNKNOWN** | No rule, no similar history, low AI confidence | L2 investigates | Raise ticket (pre-filled) | **Yes** |

**Target:** only **BOT_DEFECT** and **UNKNOWN** reach the Genie L2 queue. Everything else is
answered to the user immediately, in business language, with the right next step.

---

## 2. Solution architecture

```mermaid
flowchart LR
  subgraph Desktop["User machine (Windows 11) – one per task"]
    W[Wrapper.bat] --> G[GenieGuard.exe<br/>no AI]
    G --> B[Bot.exe<br/>WinForms RPA]
    B --> L[(Local log<br/>task folder)]
    G -. tails .-> L
  end
  subgraph AWS["AWS S3"]
    IN[incidents/incoming]
    ST[incidents/status]
    DS[status/dependencies.json]
    LG[logs/ end-of-run]
    FX[faiss/ index versions]
  end
  subgraph Central["Central POC host (Windows Server) – Python service"]
    INT[Intake] --> PAR[Parser] --> MSK[Masker + Leak gate] --> TRI[Triage engine]
    DEP[Dependency monitor<br/>probes + correlation] --> TRI
    TRI --> NOT[Notifier]
    TRI --> TKT[Ticketing]
    UI[Review UI / Status page]
  end
  subgraph Ext["External systems"]
    LLM[Internal AI platform<br/>GPT + embeddings]
    J[Jira gojira]
    M365[Microsoft 365<br/>Graph mail + Teams]
    AD[Active Directory]
    APIs[Bot dependencies<br/>APIs, ICON, SSO]
  end
  G -- incident package --> IN
  B -- end of run --> LG
  IN --> INT
  TRI --> ST --> G
  DEP --> DS --> G
  DEP -- health probes --> APIs
  TRI -- masked, only if needed --> LLM
  TKT --> J
  NOT --> M365
  NOT --> AD
  SQL[(SQL Server<br/>genie_ai schema)] --- Central
  FX --- TRI
```

### 2.1 Components

| # | Component | Where | Tech | Responsibility | Uses AI? |
|---|---|---|---|---|---|
| C1 | **GenieGuard** | User machine | C# .NET Fx 4.8 | Start/watch bot, detect error/hang/loop, stop stuck bot, upload incident package, pre-flight dependency check, show answer, rerun, raise ticket | No |
| C2 | **Intake** | Central | Python | Poll `incidents/incoming/` every 15–30 s; fallback poller for `logs/` | No |
| C3 | **Parser** | Central | Python | Records, runs, exceptions, frames, breadcrumbs, failed step, write-step reached, dependency evidence | No |
| C4 | **Masker + Leak gate** | Central | Python | Mask PII / identifiers; block any unmasked egress | No |
| C5 | **Dependency monitor** | Central | Python | Registry, health probes, outage correlation, dependency incidents, `dependencies.json` | No |
| C6 | **Triage engine** | Central | Python | Category + diagnosis: dependency → cache → rules → FAISS → LLM | Only last step |
| C7 | **Notifier** | Central | Python + Graph | User dialog status, emails, Teams posts, broadcasts | No |
| C8 | **Ticketing** | Central | Python + Jira REST | Dedup, create/comment, attach masked log, real identifiers per D-16 | No |
| C9 | **Review UI / Status page** | Central | Streamlit | Prod Support review, dependency incident declare/close, public status page for users | No |
| C10 | **Knowledge base** | Central | FAISS + SQL + S3 | Past tickets (masked), versions in S3 | Embeddings |
| C11 | **Store** | Central | SQL Server | Incidents, runs, dependencies, audit, token usage | No |

---

## 3. Dependency awareness (new)

### 3.1 Dependency registry – `config/dependencies.yaml`

```yaml
- id: ICON
  name: ICON application
  type: desktop_app
  owner_team: ICON Support
  contact: "Teams: ICON Support channel"
  used_by_bots: [IM_PROD]
  health_check: null                    # desktop app – detected from logs / correlation
  log_signatures:
    - exception_regex: "Couldn't find window with title Icon"
      also_requires_correlation: true   # alone it may be a local pop-up (ENVIRONMENT)
    - message_regex: "ICON.*(not responding|unavailable|login failed)"
- id: PRICING_API
  name: Pricing API
  type: rest_api
  owner_team: Pricing Platform
  used_by_bots: [IM_PROD, BOT_X]
  health_check:
    url: https://pricing.internal/health
    method: GET
    expect_status: 200
    timeout_s: 5
    interval_s: 120
  log_signatures:
    - host_regex: "pricing\\.internal"
    - exception_regex: "(WebException|HttpRequestException).*(503|502|504|timed out|refused)"
```

The registry is filled with the Genie team in Phase 0 (one entry per API / application each bot uses).
Hosts in this file are not secret; they let the agent name the dependency **before** masking, so the
LLM only ever sees `Pricing API`, never a host name.

### 3.2 Four ways an outage is detected

| Source | How | Speed | Notes |
|---|---|---|---|
| **A. Log evidence** | Parser finds an exception / HTTP status / host that matches a `log_signatures` entry | On the failed run | Strong signal for APIs (5xx, timeouts, refused) |
| **B. Active health probes** | Central service calls each `health_check` every 1–2 min | Before users notice | Only for dependencies with a health URL reachable from the server |
| **C. Correlation** | ≥ 3 failures with the same dependency signature from ≥ 2 users within 15 min | Minutes | Catches app outages (ICON) without health URLs; turns ambiguous signals into a confirmed outage |
| **D. Manual** | Prod Support declares "ICON down, ETA 11:00" in the Review UI | Any time | Also used to close / update an outage |

### 3.3 Dependency incident lifecycle

```mermaid
stateDiagram-v2
  [*] --> SUSPECTED: 1 failure with dependency evidence
  SUSPECTED --> OPEN: probe fails twice OR correlation threshold OR manual
  SUSPECTED --> [*]: no more failures in 15 min (treated per run)
  OPEN --> OPEN: more failures linked (no new tickets)
  OPEN --> RECOVERING: probe OK
  RECOVERING --> RECOVERED: probe OK twice / 2 successful runs / manual close
  RECOVERING --> OPEN: probe fails again
  RECOVERED --> [*]: users notified, safe reruns released
```

On **OPEN** (once per outage, not per user):
1. Post to the Prod Support Teams channel and notify the owning team's contact (email/Teams).
2. Optional: one ticket in the owning team's queue (not in the Genie L2 queue).
3. Write `status/dependencies.json` → every GenieGuard shows the outage in pre-flight and in answers.
4. Status page shows "Pricing API – down since 09:10".

On **RECOVERED**:
1. Email / toast to every affected user: "Pricing API is back – you can rerun."
2. Waiting GenieGuards rerun eligible runs automatically (no write step reached, D-13).
3. Outage summary (start, end, affected runs/users) stored for reporting.

### 3.4 Pre-flight check in GenieGuard (prevent the failure)

Before starting the bot, GenieGuard reads `status/dependencies.json` (cached ≤ 2 min):

| Mode | A dependency of this bot is OPEN |
|---|---|
| Attended | Dialog: *"The Pricing API used by this bot is unavailable since 09:10 (known issue, owner informed). Running now will fail."* → **[Notify me when it's back] [Run anyway] [Cancel]** |
| Unattended | Wait and re-check every 5 min up to `max_wait_min` (default 60); then run if recovered, otherwise skip and email the user + Prod Support "not run because Pricing API was down" |

If the file can't be read, GenieGuard runs the bot normally (never blocks the user).

### 3.5 Recommended logging improvement for the Genie team (cheap, high value)

When a bot calls an API or opens a target application, log failures in one standard line:

```text
5/20/2026 2:17:59 AM	[ERROR] : [DEP=PRICING_API] [HTTP=503] Call to GetPrices failed after 3 retries;
```

With this, dependency classification becomes exact. Until then, the regex signatures in §3.1 are used.

---

## 4. Triage engine – the decision order

Every incident goes through the same ordered steps. The first confident answer wins.
Steps 1–5 cost **0 LLM tokens**.

```mermaid
flowchart TD
  S[Masked incident] --> R0{Same run already handled?}
  R0 -- yes --> X0[Link, stop]
  R0 -- no --> R1{Dependency evidence or OPEN dependency incident for this bot?}
  R1 -- yes --> D1[EXTERNAL_DEPENDENCY<br/>link to dependency incident]
  R1 -- no --> R2{Signature cache - verified answer?}
  R2 -- yes --> V1[Verified answer]
  R2 -- no --> R3{Rule match?<br/>environment / access / data / defect / dependency}
  R3 -- yes --> V2[Rule answer]
  R3 -- no --> R4{Similar past ticket >= 0.85?}
  R4 -- yes --> V3[History answer]
  R4 -- no --> R5{Budget OK and LLM enabled?}
  R5 -- yes --> AI[1 LLM call - masked - JSON<br/>category + cause + steps]
  R5 -- no --> U[UNKNOWN]
  AI --> C{confidence >= 0.5?}
  C -- yes --> V4[AI answer - labelled not verified]
  C -- no --> U
  D1 & V1 & V2 & V3 & V4 & U --> DEC[Decision matrix section 5]
```

### 4.1 Ambiguous signals

Some errors look the same for different causes. Example from the sample log:
`TestStack.White.AutomationException: Couldn't find window with title Icon - Alternate Assets`.

| Evidence | Classified as |
|---|---|
| Only this user, ICON responsive for others | ENVIRONMENT – "close ICON pop-ups / check ICON is not frozen, rerun" |
| ≥ 3 users within 15 min, or ICON declared down | EXTERNAL_DEPENDENCY – "ICON is having problems, owner informed" |
| Same error for **all** users right after an ICON upgrade, ICON otherwise working | BOT_DEFECT – "window title changed; Genie team ticket" |

The correlator re-evaluates SUSPECTED incidents for 15 minutes: if more users hit it, earlier
incidents are re-categorised and their users get an updated message.

### 4.2 Rules – `config/rules.yaml` (examples)

```yaml
- id: HTTP_5XX
  match: { message_regex: "(\\(50[234]\\)|Service Unavailable|Bad Gateway|Gateway Timeout)" }
  category: EXTERNAL_DEPENDENCY
- id: CONN_REFUSED
  match: { exception_type: "System.Net.Sockets.SocketException" }
  category: EXTERNAL_DEPENDENCY
- id: LOGIN_REJECTED
  match: { message_regex: "(invalid credentials|password expired|account locked|401)" }
  category: ACCESS
  user_steps: ["Reset your ICON password via <portal>", "Rerun the task"]
- id: FILE_LOCKED
  match: { exception_type: "System.IO.IOException", message_regex: "being used by another process" }
  category: ENVIRONMENT
  user_steps: ["Close the Excel file named in the task folder", "Click Rerun"]
- id: INPUT_COLUMN_MISSING
  match: { message_regex: "Column '.*' does not belong to table" }
  category: DATA
  user_steps: ["Check the input file uses the latest template", "Fix and rerun"]
- id: UI_WINDOW_NOT_FOUND
  match: { exception_type: "TestStack.White.AutomationException", message_regex: "Couldn't find window" }
  category: ENVIRONMENT            # upgraded to EXTERNAL_DEPENDENCY / BOT_DEFECT by correlation (4.1)
  rerun_safe_if_no_write_step: true
```

The first rules come from the historical Jira export (one-time LLM-assisted rule mining, approved by L2).

---

## 5. Decision matrix

| Category | User message (attended dialog / email) | Rerun | Genie L2 ticket | Prod Support | Owner team |
|---|---|---|---|---|---|
| EXTERNAL_DEPENDENCY | "Not a bot problem: **Pricing API** is unavailable since 09:10. The owning team is informed. We'll tell you when it's back." | Auto when RECOVERED, if no write step reached | No | Teams post once per outage | Notified once |
| ENVIRONMENT | "Something on your PC stopped the bot: …" + 2–3 steps | Offered / auto (verified + no write step) | Only if repeats ≥ 2 runs | Daily summary | – |
| ACCESS | "Your ICON login was rejected – reset password / request role (link)" | After user action | No | Daily summary | – |
| DATA | "The input file has a problem: column X missing" | After user fixes input | No | Daily summary | – |
| BOT_DEFECT | "The bot ran into a problem it cannot handle by itself." Steps: nothing to do – Genie support is told automatically; don't rerun until the "fixed" email. Optional comment via Raise ticket. | No auto-rerun | Yes (after user submit; unattended: auto) | Ticket in L2 queue + Teams | – |
| UNKNOWN | "We couldn't identify the cause. Please review and submit the ticket." | Offered only if verified-safe | Yes | Ticket | – |

All user texts are short, non-technical, and state **whose problem it is**, **what happens next**
and **what the user should do**. Technical details are in the ticket, not the dialog.

---

## 6. End-to-end scenarios

### S1 – Attended run, external API down (first user)

1. User starts the task → wrapper → GenieGuard (pre-flight: no outage known) → bot starts.
2. Bot logs `[ERROR] … WebException: The remote server returned an error: (503) Service Unavailable`; exits non-zero.
3. GenieGuard uploads the incident package; toast "Checking what happened…".
4. Central: parse → mask → triage step 1: rule `HTTP_5XX` + host matches `PRICING_API` → **EXTERNAL_DEPENDENCY**; dependency incident **SUSPECTED**; probe called immediately → fails → **OPEN**.
5. Status written: dialog *"Not a bot problem – Pricing API unavailable. [Notify me when it's back] [Close]"*.
6. Teams post to Prod Support + owner team contact. **No Genie ticket.**
7. Probe OK twice → **RECOVERED** → GenieGuard (still waiting) shows "Pricing API is back – Rerun now?" (auto in unattended mode if no write step reached).

### S2 – Same outage, next users

1. **Pre-flight**: GenieGuard reads `dependencies.json` → warns *before* the run. Most users wait → no failure at all.
2. A user who clicks "Run anyway" and fails is linked to the open outage in seconds (triage step 1) – 0 tokens, no ticket.

### S3 – Attended run, user-machine problem (sample log case)

1. Bot can't find the ICON window, repeats for each item → GenieGuard detects **ERROR_LOOP** (3 identical errors) → asks "Genie seems stuck – stop and get help?" → stops the bot.
2. Triage: no dependency incident; rule `UI_WINDOW_NOT_FOUND` → **ENVIRONMENT**; failed in *Duplicate check* (no write step).
3. Dialog: "ICON 'Alternate Assets' window did not open. 1) Close any ICON pop-up 2) Check ICON is not frozen → Rerunning in 30 s [Rerun now] [Cancel] [Raise ticket]".
4. If 2 more users hit it within 15 min → re-categorised as ICON outage (S1 path), users get updated message.

### S4 – Hang with no error

1. Bot window "Not Responding" for 60 s, or no log line for 5 min → GenieGuard **HANG_UI / HANG_SILENT**.
2. Attended: consent dialog → stop. Unattended: stop after timeout.
3. Incident package includes last 50 log lines + current step; triage as normal (often ENVIRONMENT or EXTERNAL_DEPENDENCY via correlation).

### S5 – Unattended run, any failure

Same triage; no dialogs. Actions per decision matrix; user **and** Prod Support emailed (D-15);
auto-rerun only if verified, no write step reached, max 1; dependency outages wait for RECOVERED (max 60 min).

### S6 – New bot defect

1. No dependency, no cache, no rule, no similar ticket ≥ 0.85 → **1 LLM call** (masked, ~2k tokens ≈ $0.003).
2. AI says BOT_DEFECT, confidence 0.7 → dialog "This looks like a Genie bot problem (AI suggestion – not verified). Review the ticket and submit."
3. User adds comments → Submit → Jira ticket (real failing ISINs per D-16, masked personal data) + email to support mailbox + Teams.
4. L2 fixes; on resolution Prod Support approves the root cause in Review UI → signature cache → next occurrence answered instantly for everyone, 0 tokens.

```mermaid
sequenceDiagram
  actor U as User
  participant G as GenieGuard
  participant S as S3
  participant A as Central agent
  participant D as Dependency monitor
  participant T as Jira / M365
  U->>G: start task
  G->>S: read status/dependencies.json (pre-flight)
  alt dependency down
    G->>U: "Pricing API down since 09:10 - wait / run anyway"
  end
  G->>G: run bot, watch log / hang / loop
  G->>S: incidents/incoming/run_id
  A->>S: poll incoming
  A->>A: parse, mask, triage
  A->>D: dependency evidence?
  D-->>A: OPEN incident PRICING_API
  A->>S: incidents/status/run_id (category, message, rerun)
  G->>S: poll status
  G->>U: business message + actions
  opt BOT_DEFECT / UNKNOWN
    U->>G: review template, Submit
    G->>S: incidents/submitted/run_id
    A->>T: Jira ticket + email + Teams
  end
  D->>S: RECOVERED in dependencies.json
  G->>U: "back - rerun?" / auto-rerun if safe
```

---

## 7. Data contracts

### 7.1 S3 layout

```
<bucket>/
  logs/<bot>/<date>/<user>/<file>.log            # existing, end-of-run upload (fallback intake)
  incidents/incoming/<run_id>/log.txt            # GenieGuard → central (write-only key)
  incidents/incoming/<run_id>/meta.json
  incidents/submitted/<run_id>.json              # user's reviewed template + comments
  incidents/status/<run_id>.json                 # central → GenieGuard (read by GUID only)
  status/dependencies.json                       # central → all GenieGuards (read)
  faiss/v<N>/index.faiss + manifest.json         # central only
```
Lifecycle: `incidents/` 30 days; `faiss/` keep last 5 versions.

### 7.2 `meta.json` (GenieGuard → central)

```json
{
  "schema": 1, "run_id": "9f1c…", "parent_run_id": null,
  "bot": "IM_PROD", "bot_version": "1.0.5.14", "task_folder": "C:\\…",
  "user_id": "<employee no.>", "machine": "<host>", "mode": "attended",
  "started_at": "2026-05-20T02:17:26+08:00", "ended_at": "2026-05-20T02:18:40+08:00",
  "exit_code": 1, "failure_type": "ERROR_LOOP",
  "last_step": "Running Duplicate check", "write_step_reached": false,
  "preflight": { "checked": true, "open_dependencies": [] },
  "guard_version": "0.1.0"
}
```
`user_id` and `machine` are used for routing only and masked before any AI call.

### 7.3 `status/<run_id>.json` (central → GenieGuard)

```json
{
  "schema": 1, "run_id": "9f1c…", "state": "DIAGNOSED",
  "category": "EXTERNAL_DEPENDENCY", "owner": "Pricing Platform",
  "source": "dependency",             // dependency | verified | rule | history | ai
  "verified": true,
  "title": "Pricing API is unavailable – not a bot problem",
  "message": "The Pricing API used by this bot has been unavailable since 09:10. The owning team is informed.",
  "user_steps": [],
  "dependency_incident": { "id": "DI-0042", "dependency": "Pricing API", "since": "09:10", "status": "OPEN" },
  "rerun": { "allowed": true, "mode": "on_recovery", "delay_s": 60 },
  "ticket": { "recommended": false, "template": null, "key": null },
  "kill_switch": { "auto_rerun": true }
}
```

### 7.4 `status/dependencies.json`

```json
{ "generated_at": "2026-05-20T09:12:00+08:00",
  "dependencies": [
    { "id": "PRICING_API", "name": "Pricing API", "status": "OPEN", "since": "09:10",
      "incident": "DI-0042", "message": "Unavailable – owner informed", "eta": null,
      "used_by_bots": ["IM_PROD", "BOT_X"] },
    { "id": "ICON", "name": "ICON application", "status": "OK" } ] }
```

---

## 8. Data model (SQL Server, schema `genie_ai`)

| Table | Purpose / key columns |
|---|---|
| `runs` | run_id, parent_run_id, bot, version, user_id_fp (HMAC fingerprint), machine_fp, mode, exit_code, failure_type, last_step, write_step_reached, started_at, ended_at |
| `incidents` | incident_id, run_id, signature, category, source, verified, confidence, state, dependency_incident_id, rerun_decision, jira_key, created_at, updated_at |
| `signatures` | signature, verified_answer_json, approved_by, approved_at, hit_count |
| `dependencies` | dependency_id, name, type, owner_team, health_url, enabled |
| `dependency_checks` | dependency_id, checked_at, ok, http_status, latency_ms |
| `dependency_incidents` | di_id, dependency_id, state, opened_at, recovered_at, source (log/probe/correlation/manual), affected_runs, affected_users, eta, note |
| `notifications` | id, incident_id / di_id, channel (dialog/email/teams), audience (user/support/owner), sent_at, status |
| `tickets` | jira_key, incident_id, signature, status, resolution, synced_at |
| `kb_documents` | doc_id, jira_key, masked_text, signature, faiss_version |
| `token_usage` | incident_id, model, tokens_in, tokens_out, cost_usd, cache_hit, at |
| `audit` | entity, entity_id, action, actor, details (no raw values), at |

---

## 9. Masking, re-identification and guardrails (summary)

- Masking right after parsing; leak gate on every egress (LLM, embeddings, Teams, reports, logs) – `POC_PLAN.md` §5.
- The AI platform keeps prompts → masking and leak gate are mandatory (GUARDRAILS G1.5).
- Dependency names come from the registry, so the LLM sees "Pricing API", never hosts or URLs.
- Real business identifiers of failed items only in Jira and the user's own dialog/email (D-16).
- AI only advises; reruns are decided by rules + write-step check + dependency state (GUARDRAILS G2.4).

---

## 10. Configuration files

| File | Lives | Content |
|---|---|---|
| `guard.json` (per bot) | Task download | enabled, mode default, hang thresholds, write_step_markers, auto_rerun, max_wait_min, dependencies used, S3 prefixes |
| `rules.yaml` | Task download (copy) + central | Known-error rules with category, user steps, rerun flag |
| `dependencies.yaml` | Central | Registry (§3.1) |
| `masking.yaml` | Central | Recognizers, context words, allow-list |
| `.env` / Credential Manager | Central | AI platform, Jira PAT, Graph app, SQL (Windows auth), HMAC key, budgets |

---

## 11. Notification matrix

| Event | User (dialog / email) | Prod Support (Teams / mailbox) | Owner team |
|---|---|---|---|
| Dependency outage OPEN | Affected users: message; others: pre-flight warning | Teams post once | Email/Teams once |
| Dependency RECOVERED | "Back – rerun" / auto-rerun result | Teams update with summary | Summary |
| Environment / access / data issue | Steps to fix | Daily summary | – |
| Auto-rerun succeeded | "Fixed by rerun" | Daily summary | – |
| Bot defect / unknown | Ticket ready → submitted → key | Jira L2 + Teams | – |
| Ticket resolved | Email | – | – |
| Unattended failure (any) | Email | Email to support mailbox + Teams | per category |

---

## 12. Non-functional targets (POC)

| Item | Target |
|---|---|
| Failure → answer on user's screen | ≤ 60 s (15–30 s intake polling + triage) |
| Outage detection with health probe | ≤ 4 min (2 failed probes at 2-min interval) |
| Outage detection by correlation | ≤ 15 min |
| GenieGuard failure | Never blocks the bot; exit code passed through |
| Central service down | GenieGuard shows "couldn't analyse – email support" (today's process) |
| Cost | ≤ $0.003 per AI diagnosis; cap 200k tokens/day |

---

## 13. Metrics

| Metric | Why |
|---|---|
| **% failures classified as non-bot** (dependency / environment / access / data) | Shows how many "bot issues" were never bot issues |
| **Tickets avoided** (non-bot categories + outage linking + pre-flight warnings) | L1/L2 effort saved |
| Failures prevented by pre-flight | Value of dependency monitoring |
| Time failure → user message | User experience |
| Auto-rerun success rate | Self-healing value |
| Classification accuracy (L2 sample review) | Quality |
| % incidents at 0 LLM tokens, cost/day | Cost control |
| Leak-gate blocks | Must be 0 escapes |

---

## 14. Delivery plan (updated)

| Week | Central (Python) | GenieGuard (C#) |
|---|---|---|
| 1 | Setup, SQL schema, config, S3 intake, parser | Wrapper change, child launch, log tail, exit code |
| 2 | Masking + leak gate + golden corpus | Error / hang / loop detection, stop with consent, incident upload |
| 3 | **Dependency registry, probes, correlation, `dependencies.json`** | **Pre-flight check**, status polling, dialog |
| 4 | Triage: rules (incl. category rules), cache, FAISS build from Jira export | Rerun logic (write-step markers, on-recovery wait), unattended mode |
| 5 | LLM diagnoser (budget, metering, injection-safe prompt), decision matrix | Raise-ticket form, fallback to email, kill switch |
| 6 | Ticketing (Jira PAT, D-16), Graph email, Teams webhook, Review UI + status page | Pilot packaging in task download |
| 7 | Guardrails sign-off (GUARDRAILS checklist), shadow pilot | Pilot on 2–3 machines |
| 8 | Live pilot (~10 users) + metrics report, go/no-go | Fixes |

---

## 15. Additional prerequisites for this design

| ID | Question | Owner |
|---|---|---|
| N1 | List of **APIs and applications** each pilot bot depends on, with owning team and contact | Genie team |
| N2 | Do those APIs have **health endpoints** reachable from the central Windows Server? | Genie team / API owners / Network |
| N3 | Is there an **ITSM / outage tool** (e.g. ServiceNow major incidents) we can read to know about outages already declared? | Prod Support |
| N4 | Do current logs include HTTP status codes / URLs when an API call fails? Can the `[DEP=…]` line (§3.5) be added? | Genie team |
| N5 | Correlation thresholds acceptable (3 failures, 2 users, 15 min)? | Prod Support |
| N6 | Who may declare / close an outage manually in the Review UI? | Prod Support lead |
| N7 | Links for self-service: password reset, ICON access request, input template location | Prod Support / business |

---

## 16. Closing the loop – fix verification and ticket follow-up (added)

Two gaps in the first version: (a) the service never learned whether a suggested fix actually
worked, and (b) after "Raise ticket" the user had no visibility of L2 picking it up.

### 16.1 How the service knows a fix worked

A fix is **verified by evidence, not by assumption**: the next run of the same task by the same user.

| Step | What happens |
|---|---|
| 1. Answer shown | Dialog buttons: **[Done – rerun now] [Raise ticket] [Close]**. GenieGuard writes a *pending incident* record locally (`%LOCALAPPDATA%\GenieGuard\pending.json`: task, incident_id, run_id, expires in 24 h). |
| 2a. User fixes and clicks *Done – rerun now* | The same GenieGuard relaunches the bot with `parent_run_id` = failed run. The user does **not** need to stop GenieGuard or restart the task. |
| 2b. User closes and starts the task again later via Wrapper.exe | The new GenieGuard finds the pending record for that task and links the new run (`parent_run_id`, `incident_id`). |
| 3. Outcome reported | For every **linked** run, GenieGuard sends a small outcome record at the end – success or failure – to `incidents/outcome/{run_id}.json` (no log on success). |
| 4. Resolution Verifier (central) | **Success** → incident `RESOLVED_VERIFIED` (by rerun). **Same error signature** → `FIX_FAILED` → dialog offers the pre-filled ticket at once ("The suggested fix didn't work – raise a ticket?"), unattended → ticket raised automatically. **Different error** → new incident linked to the old one. **No rerun within 24 h** → one follow-up email "Did you get it working? [Yes] [No – raise ticket]"; no answer in 3 days → `CLOSED_UNCONFIRMED`. |
| 5. Optional confirmation | After a successful linked rerun (attended): one-click toast "Did this fix your issue? Yes / No". A *No* reopens the incident. |
| 6. Learning | Each fix keeps a success rate per error signature. A verified answer whose success rate drops below 70 % (≥ 5 uses) is demoted from auto-advice and flagged for Prod Support review; only `RESOLVED_VERIFIED` cases promote a new answer to the verified cache. |

```json
// incidents/outcome/{run_id}.json
{ "schema": 1, "run_id": "b77e…", "parent_run_id": "9f1c…", "incident_id": "INC-000123",
  "bot": "IM_PROD", "result": "SUCCESS", "exit_code": 0, "signature": null,
  "rerun_type": "user_after_fix", "ended_at": "2026-05-20T03:02:10+08:00" }
```

### 16.2 How the user knows L2 is handling the ticket

| Stage | User sees | Source |
|---|---|---|
| Submit | Dialog: **"Ticket GEN-456 raised. The Genie L2 team will respond within <SLA>. You'll get email updates."** | Ticketing service response (status file) |
| Duplicate | "This issue is already reported as **GEN-123** (in progress). You've been added to it and will get the updates." | Dedup by signature (open ticket) |
| Acknowledgement | Email with ticket key, summary, SLA, link | Graph mail (user = reporter or watcher in Jira) |
| Assigned / In progress | Email + Teams: "GEN-456 picked up by L2" | **Ticket Tracker** – Jira webhook (or 5-min poll) |
| Needs info | Email: L2's question, reply link | Jira comment → Tracker |
| Next task launch | GenieGuard banner: "Your ticket GEN-456 for IM PROD: In progress" | Tracker writes `status/users/{user_fp}/tickets.json` (masked, own tickets only) |
| Resolved | Email: "GEN-456 resolved – please rerun the task" → the rerun is verified as in 16.1 → if it fails again the ticket is **reopened automatically** | Tracker + Resolution Verifier |
| SLA watch | Not picked up within SLA → reminder to the L2 Teams channel; 2× SLA → Prod Support lead | Tracker |

### 16.3 Incident lifecycle (complete)

```mermaid
stateDiagram-v2
  [*] --> DETECTED
  DETECTED --> DIAGNOSED
  DIAGNOSED --> FIX_SUGGESTED: env / access / data / outage
  DIAGNOSED --> TICKET_DRAFT: bot defect / unknown
  FIX_SUGGESTED --> AWAITING_VERIFICATION: user fixes or auto-rerun
  AWAITING_VERIFICATION --> RESOLVED_VERIFIED: linked rerun succeeds
  AWAITING_VERIFICATION --> FIX_FAILED: same error again
  AWAITING_VERIFICATION --> CLOSED_UNCONFIRMED: no rerun / no reply
  FIX_FAILED --> TICKET_DRAFT
  TICKET_DRAFT --> TICKET_OPEN: user submits (or auto when unattended)
  TICKET_OPEN --> IN_PROGRESS: L2 picks up
  IN_PROGRESS --> TICKET_RESOLVED
  TICKET_RESOLVED --> AWAITING_VERIFICATION: user asked to rerun
  RESOLVED_VERIFIED --> [*]
```

### 16.4 Other gaps closed in this revision

| Gap | Fix |
|---|---|
| Successful runs were invisible | Outcome record for linked reruns (16.1); optionally all runs later for success-rate metrics |
| Duplicate tickets when many users click *Raise ticket* | Dedup by signature → user added as watcher of the existing ticket |
| No path back from Jira | Ticket Tracker (webhook / poll) → user updates, reopen, verified-answer promotion |
| Central service unreachable | GenieGuard fallback: "Couldn't analyse automatically – email support" with run id; package retried later |
| Unattended runs have no one to confirm | Outcome record is the confirmation; failed fix → automatic ticket |
| End-of-run log (`logs/`) and incident package both arrive | Deduplicated by `run_id` |
| User needs a Jira account to be reporter | If not, user is stored in a "Requester" field and all updates are sent by the Tracker by email (question G8) |

New prerequisite questions: **G8** – do business users have Jira accounts (reporter / watcher)?
**G9** – L2 first-response SLA to show users? **G10** – Jira webhooks allowed to the central server, or poll?
