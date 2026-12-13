# From local to UAT: many users, reruns and closing the loop – plan

Status: **plan for review**. Nothing here is built yet unless it says "exists".

This answers four questions:

1. How do we move from a laptop to UAT, where the Genie team uses it?
2. What happens when many users' logs arrive at the same time?
3. When the user clicks **Rerun**, how does GenieGuard stop the stuck bot, restart it and mark it as a rerun?
4. How does the AI service learn that the rerun worked? How does it then record that in Jira and the knowledge base?

---

## 1. The whole picture

```mermaid
flowchart LR
  subgraph PC["User's PC (many users)"]
    W[Wrapper.exe] --> G[GenieGuard]
    G -->|starts / watches / stops| B[Bot.exe]
  end
  subgraph S3["S3 – UAT bucket"]
    IN["incidents/incoming/{run}"]
    ST["incidents/status/{run}.json"]
    OUT["incidents/outcome/{failed run}.json"]
    SUB["incidents/submitted/{run}.json"]
    LOGS["BOT_LOG/{bot}/{task}/…"]
  end
  subgraph SRV["UAT server – Genie AI service (1 process)"]
    P[Intake poller] --> Q[Work queue<br/>user waiting first]
    Q --> T[Triage workers ×4]
    T --> DB[(SQL Server)]
    L[Lifecycle: wait for rerun] --> DB
    R[Resolution recorder] --> DB
    R --> KB[(FAISS index + S3 copy)]
    I[Integration worker] --> J[(Jira)]
    I --> M[(Email)]
  end
  G -->|failure: log + meta| IN
  ST -->|answer| G
  G -->|rerun result| OUT
  G -->|user raised ticket| SUB
  B -->|end of run| LOGS
  IN & OUT & SUB & LOGS --> P
  T --> ST
```

GenieGuard talks to the service only through S3 files, and those file formats already exist. The service runs as
**one** process: one poller, so no file is ever handled twice. Inside that process a small pool of workers does the
triage in parallel.

---

## 2. Moving to UAT

`docs/DEPLOY_UAT_WINDOWS.md` covers the install. These are the decisions and additions for **real users**:

| # | Step | Who | Notes |
|---|---|---|---|
| 1 | Windows Server, service account, SQL Server database `GenieAI_UAT`, IIS site, firewall | Infra / DBA | The first start against SQL Server is the real test. Plan one day for it. |
| 2 | Release folder + **your own `connectors/` folder** + `.env` from `uat.env.example` | Genie AI team | Run `python -m genie_ai.contract_check` before starting the service. |
| 3 | Passkeys in Genie Auth: S3 keys + bucket, OpenAM, Jira service account | Genie AI team | `GENIE_GENIE_AUTH_PSID_MODE=login_user` in UAT, as now |
| 4 | AD groups → roles (manager / admin / viewer) | AD team | Genie team members in **admin** (they act as L2 in UAT) |
| 5 | Jira: test project + epic (as in DEV) | Jira admin | Tickets created in UAT never reach the real L2 queue |
| 6 | Email: UAT allow-list = Genie team addresses only | Genie AI team | UAT can never email real business users. This rule already exists. |
| 7 | `GENIE_INTAKE_AUTO_PROCESS=true` in UAT once the Genie team's test runs start | Genie AI team | Turns on real-time processing. This is an existing setting, not a code change. |
| 8 | Pilot mode **live** for the Genie team's machines only | Manager | GenieGuard shows answers. All other users stay in shadow mode. |
| 9 | Acceptance run: the 6 scenarios in §6 | Genie team + us | Sign-off before the pilot |

**One rule for UAT and PROD: one service instance per environment.** Two copies would both poll S3, so the same file
could be handled twice and Jira or email could get duplicates. The service will take an exclusive lock in SQL when it
starts. A second copy then runs only the web console, without the poller.

---

## 3. Many users at the same time

**Today**

- The poller checks S3 every 20 s and handles new files **one after another**.
- Every file is marked done once handled. Every run has a unique `run_id`. If the same file arrives twice, the existing
  incident is returned, so nothing is duplicated.
- Answers from a rule or an approved answer take well under a second. An AI answer takes about 5–10 s.
- At the expected load (10 users, about 5 failures a day) this is plenty. The weak spot is a **burst**. For example,
  ICON goes down and 20 users fail within a minute. The 20th user would then wait about 3 minutes for an answer.

**Proposed**

```mermaid
flowchart TD
  A[Poller lists new files] --> B{Kind}
  B -->|GenieGuard failure<br/>user is waiting| Q1[High priority]
  B -->|Rerun result / ticket submit| Q1
  B -->|Bot log folder| Q2[Normal priority]
  Q1 & Q2 --> C[4 triage workers]
  C --> D{Same error already<br/>answered in last 10 min?}
  D -->|yes| E[Reuse that answer<br/>0 tokens, < 1 s]
  D -->|no| F{Rule / approved answer / outage?}
  F -->|yes| G[Answer, 0 tokens]
  F -->|no| H[AI call<br/>daily token cap]
  E & G & H --> I[status file → GenieGuard]
  H -.->|cap reached| J[Safe fallback answer + L2 queue]
```

1. **Priority.** Runs where a user is waiting at the screen (GenieGuard) go before files from the bot log folder.
2. **4 workers.** Triage runs in parallel. Database writes stay safe because each run is its own record, and SQL Server
   handles the locking.
3. **Burst de-duplication.** When the same error signature arrived in the last 10 minutes, the new run gets the same
   answer without another AI call. The outage detector and known issues then group these runs, as they do today.
4. **Limits stay in force.** The daily AI token cap still applies. If the cap is reached, the user gets a safe fallback
   answer ("Genie support will look at this") and the incident goes to L2.
5. **Visibility.** The Admin page shows the queue length, the oldest waiting item and the time to answer. This is the
   POC measure "answer on screen in < 60 s".

---

## 4. Rerun: how GenieGuard does it and how it is linked

**The key idea.** Every run has its own `run_id`. A rerun gets a **new** `run_id` and carries the failed run's ID as its
`parent_run_id`. Everything downstream follows from that link: the fix check, Jira and the knowledge base. The service
already handles `parent_run_id` and the `outcome/` files.

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant G as GenieGuard
  participant B as Bot.exe (run A)
  participant S as S3
  participant AI as Genie AI service
  B-->>G: exit code ≠ 0, or hung (no log line for N min)
  G->>B: (hung) stop only this process tree
  G->>S: incoming/A: log + meta {run_id A, task, user}
  G->>G: save A locally (%LOCALAPPDATA%\GenieGuard\runs\A.json)
  AI->>S: poll → triage A
  AI->>S: status/A.json (answer, rerun allowed?)
  S-->>G: status/A.json
  G->>U: dialog: cause + steps + [Rerun now] [Raise ticket]
  U->>G: follows the steps, clicks Rerun now
  G->>B: start Bot.exe again (run B), parent = A
  alt rerun succeeds (exit 0)
    G->>S: outcome/A.json {result: success, rerun_run_id: B}
  else rerun fails again
    G->>S: incoming/B: log + meta {parent_run_id: A}
    Note over AI: B is triaged as usual, and A is marked<br/>"Advice did not fix it"
  end
  AI->>S: poll outcome/A → A resolved → record the resolution (§5)
```

**What GenieGuard must do. This is the C# work; the file formats are already defined in `DESKTOP_INTEGRATION.md`.**

| Situation | GenieGuard behaviour |
|---|---|
| Bot hung | Detected by no new log line for N minutes, or the window not responding. Stop **only** the process tree it started, never ICON or Excel. Upload the local log. |
| User clicks **Rerun now** | The bot process has already ended (or was stopped above). Start the same task again with the same wrapper arguments, under a new `run_id` with `parent_run_id` = the failed run. Only offered when the answer says the rerun is safe (no write step reached). |
| User closes the dialog and reruns later from the wrapper menu | GenieGuard checks its local list: was there a failed run of **the same task** in the last 2 days? If yes, the new run gets that run as its parent. This makes a later manual rerun count too. |
| GenieGuard itself is restarted (PC reboot) | The local `runs\*.json` file survives the restart, so the link is not lost. |
| Rerun result | Exit code 0 → `outcome/{A}.json` with result **success**. Failure → the normal failure upload with `parent_run_id`. |
| Several bots at once | Each task gets its own GenieGuard instance and its own `run_id`. The same task can't run twice at once, as today. |

**Without GenieGuard (DEV/UAT today).** The next log of the same bot, task and user within 2 days counts as the rerun.
This exists already.

**Before GenieGuard is built,** a **GenieGuard simulator** in the console (DEV/UAT only) lets the Genie team play each
step: "user clicked Rerun – it worked / it failed / user raised a ticket". It writes the same S3 files GenieGuard will
write, so the whole loop can be accepted in UAT before the C# work is done.

---

## 5. The rerun worked: Jira and the knowledge base

When an incident becomes **Resolved** (the rerun succeeded), the service records the fix in one place and updates Jira
and the knowledge base from there:

```mermaid
flowchart TD
  R[Incident resolved<br/>rerun succeeded] --> A{Approved answer<br/>for this error?}
  A -->|yes| P[proven +1]
  A -->|no| N[Suggest one to L2:<br/>'this AI answer fixed it – save for everyone?']
  R --> J{Jira ticket?}
  J -->|incident ticket| C1[Comment: 'Rerun succeeded on DATE after: STEPS'<br/>L2 decides whether to close]
  J -->|known issue ticket| C2[Added to the daily summary comment:<br/>'N reruns succeeded after the workaround']
  J -->|no ticket| C3[Resolution record per error type<br/>see below]
  R --> K[Resolution document in the KB<br/>symptom → cause → fix → proof]
  K --> T{Proven and L2-approved?}
  T -->|yes| KA[Tier A – may be shown to users]
  T -->|not yet| KB[Tier B – L2 only]
  KA & KB --> X[Index refreshed<br/>nightly or on click]
```

**Jira**

- **The incident already has a ticket** (raised by the user, or unattended): a comment with the date, the advice that
  worked and the rerun run ID. It contains no user names or employee numbers. The ticket is **not** closed
  automatically; L2 decides that.
- **The incident is part of a known issue:** no comment per run. The existing daily summary comment gets a line such as
  "4 reruns succeeded after the workaround".
- **No ticket (the most common case: L1 fixed it):** a Jira ticket per incident would flood Jira. Instead there is
  **one resolution record per error type**:
  - It's created once, the first time that error is proven fixed, under the epic, already in status *Done*.
  - The summary reads `[Genie L1] IM – Excel issue during data processing (resolved by user)`, with the cause, the fix
    steps and counts.
  - Later fixes of the same error only update the counts in the daily summary.
  - This keeps Jira the complete history, which is where the knowledge base is imported from, without adding noise.
  - This needs your answer to question 1 below.

**Knowledge base**

- **A resolution document is added to the KB:**
  - Symptom: the error type and the cleaned-up, masked message.
  - Cause: the category plus the L2 note.
  - Fix: the steps that worked.
  - Proof: N successful reruns.
- **Tier A** when the answer is L2-approved **and** proven by at least one successful rerun. Otherwise **Tier B**,
  which L2 sees but users don't. This is the same rule as the Jira import.
- **Why this matters:** an approved answer only matches the **exact** same error. The KB document also helps with
  **similar** errors, e.g. the same COM error in another task.
- **Index updates are incremental.** Only new documents are embedded, which costs a fraction of a cent, nightly or on
  click.
- **Nothing raw goes in.** Everything is masked, as for the Jira import.

---

## 6. UAT acceptance scenarios (with the Genie team)

| # | Scenario | Expected |
|---|---|---|
| 1 | Excel locked, user closes Excel, clicks Rerun → success | Answer < 60 s, incident **Resolved**, approved answer **proven 1**, KB document added |
| 2 | Same as 1, but the rerun fails | **Advice did not fix it** in Needs review, the failed rerun is a new incident linked to the first |
| 3 | Bot hangs | GenieGuard stops only the bot, uploads the log, answer shown |
| 4 | 10 users fail with the same error within 1 minute | One AI call at most, every user answered < 60 s, outage or known issue proposed |
| 5 | Bot defect → user raises ticket → L2 fixes → user reruns → success | Ticket in the test project, comment "rerun succeeded" added, user emailed (allow-listed) |
| 6 | No rerun for 2 days | Closed automatically as "No rerun within 2 days" |

Scenarios 1, 2, 5 and 6 can be run with the simulator before GenieGuard exists. Scenarios 3 and 4 need GenieGuard, or
a load script that writes the S3 files.

---

## 7. Work and order

| # | Work | Effort | Depends on |
|---|---|---|---|
| 1 | Single-instance lock, queue with priority, 4 workers, burst de-duplication, queue health on Admin | 1.5 days | – |
| 2 | GenieGuard simulator (DEV/UAT) | 0.5 day | – |
| 3 | Resolution recorder: Jira comment on resolve, known-issue summary line, "save this AI answer?" suggestion | 1 day | – |
| 4 | Resolution documents in the KB + incremental index refresh | 1 day | 3 |
| 5 | L1 resolution record in Jira per error type | 0.5 day | question 1 |
| 6 | UAT install + acceptance (§2, §6) | 2–3 days with Infra | 1–4 |
| – | GenieGuard (C#): rerun handshake, hang stop, local run list | C# developer, in parallel | the file formats already exist |

About 4.5 days of our work, plus the UAT install. Together with the GenieGuard work this fits before 30 Jan if UAT is
installed in the first week of January.

## 8. Questions

1. **Incidents fixed by the user without a ticket:** should Jira get **one resolution record per error type** (created
   *Done*, counts updated), or should they be kept **only in the knowledge base**? Recommended: one record per error
   type.
2. **UAT emails:** may the Genie team's own addresses be on the UAT allow-list, so they receive the user emails while
   testing?
3. **When a ticket's rerun succeeds:** should the service only comment (recommended), or also move the Jira ticket to
   *Resolved*?
4. **Hang detection:** how many minutes without a new log line count as "stuck" for IM tasks? Some steps, like a large
   ICON download, may be slow but healthy.
