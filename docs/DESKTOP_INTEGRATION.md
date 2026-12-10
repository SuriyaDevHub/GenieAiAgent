# Genie AI Agent – Desktop Integration Design (L1 support on each user's machine)

| | |
|---|---|
| **Version** | 1.0 – draft |
| **Related** | [`POC_PLAN.md`](POC_PLAN.md) · [`POC_PREREQUISITES.md`](POC_PREREQUISITES.md) (section M) |
| **Problem** | Genie bots are C#/.NET WinForms executables that run **on each user's Windows machine**. A wrapper batch file downloads the bot `.exe` as a task and starts it. When a bot fails, the window often freezes and the user doesn't know what to do. |
| **Goal** | The AI agent acts as **L1 support for the user, on their machine**: it notices the failure, explains it, suggests the fix, offers a rerun, and raises a ticket only when needed. |

---

## 1. Current setup (as described)

```
User machine
  Wrapper bot (batch file)
     ├── downloads task: <Bot>.exe (+ config)
     └── starts <Bot>.exe  ──► WinForms automation (ICON, Excel, …)
                                  └── writes log ──► AWS S3
```

Gaps for L1 support:
- Nobody watches the run. If the bot hangs, the window shows "Not Responding" and the user waits or kills it.
- The log may reach S3 late, or never if the bot is killed.
- The user fills the support template and emails it by hand.

---

## 2. Recommended architecture: thin desktop companion + central AI agent

> **Small, rule-based helper on each machine. The AI part runs in one central place.**

```
┌──────────────────────── User machine ────────────────────────┐        ┌──────────── Central (POC host) ────────────┐
│ Wrapper.bat                                                   │        │ Genie AI Agent (Python – existing plan)    │
│   └─► GenieGuard.exe  (new, small C# app, no AI)              │        │   intake  → parse → mask → diagnose        │
│          ├─ starts <Bot>.exe as a child process               │        │   (cache → rules → FAISS → 1 LLM call)     │
│          ├─ watches: exit code, log lines, hang, repeats      │  S3 or │   → template → status for the user         │
│          ├─ on problem: upload incident package ─────────────┼─HTTPS─►│   → Jira + email (after user submits)      │
│          ├─ shows the user what happened + what to do ◄───────┼────────┤   signature cache shared by ALL users      │
│          └─ buttons: Rerun · Raise ticket · Close            │        │   token metering / budgets                 │
└───────────────────────────────────────────────────────────────┘        └────────────────────────────────────────────┘
```

### 2.1 Why not run the AI agent on every user's machine?

| Concern | Agent on every desktop | Thin companion + central agent |
|---|---|---|
| **Token cost** | Every machine diagnoses the same error again; no shared cache | One diagnosis per new error; **every other user gets it from the shared cache at 0 tokens** |
| **Secrets** | AI platform / OpenAM, Jira credentials on every desktop | Only on the central host |
| **PII control** | Masking and leak check in many places | One masking pipeline, one leak check |
| **Deployment** | Python, FAISS index, models config on every PC | One small `.exe` delivered the same way as the bot |
| **Updates** | Every desktop | Rules / prompts / index change centrally |
| **Offline** | Works | Known-error rules are also shipped to the desktop (§4.4), so common fixes still work offline |

---

## 3. GenieGuard – the desktop companion

A small C# app (same skills and tooling as the bots), delivered **through the existing task download**,
so nothing has to be installed on user machines.

### 3.1 How it is plugged in – one line in the wrapper

```bat
:: before
start "" /wait "%TASK_DIR%\IM_PROD.exe" %BOT_ARGS%

:: after
"%TASK_DIR%\GenieGuard.exe" --bot "%TASK_DIR%\IM_PROD.exe" --bot-name "IM PROD" --log "%BOT_LOG%" -- %BOT_ARGS%
```

The bot `.exe` itself does **not** need to change for the POC.

### 3.2 What it does

| # | Responsibility | How |
|---|---|---|
| 1 | **Start and own the run** | Creates a `run_id` (GUID), starts the bot as a child process, records user, machine, bot, version, start time. Solves "no run ID in the log". |
| 2 | **Watch the log** | Tails the bot's **local** log file (same format as in S3). Sees `[ERROR]` lines the moment they are written. |
| 3 | **Detect failure** | Any of: non-zero exit code · `[ERROR]` line · process crash · **hang** (below) · user closes the bot mid-run. |
| 4 | **Detect hang** | `Process.Responding == false` for > N s ("Not Responding" window) **or** no new log line for > M min **or** the same error signature repeated K times in a row (the loop seen in the sample: every security failing the same way). |
| 5 | **Stop a stuck run (with consent)** | Asks: *"Genie seems stuck at 'Checking duplicate' for 3 min. Stop it and get help?"* → kills the bot process tree. Optional: close the target app (ICON) only if configured as safe. This fixes the "window stuck" experience **without changing the bot**. |
| 6 | **Send the incident package** | Immediately uploads: log (raw – same data that already goes to S3 today) + `meta.json` (run_id, bot, version, user, machine, exit code, failure type, last 20 lines). Doesn't wait for the bot's normal end-of-run upload. |
| 7 | **Show progress** | Toast: *"Genie hit a problem. Checking what happened…"* |
| 8 | **Show the answer** | Polls for the result (typically 5–30 s), then shows a small dialog (§4.2). |
| 9 | **Rerun** | If the result says *rerun-safe*, the **Rerun** button relaunches the bot with the same arguments – self-healing without any API in the bot. Max 1 assisted rerun per run; the rerun is linked to the original `run_id`. |
| 10 | **Raise ticket** | Opens the pre-filled support template; the user adds comments (this is the **human-in-the-loop** box in the To-Be diagram) and clicks **Submit**. |
| 11 | **Fallback** | Central service unreachable → *"Couldn't analyse automatically – click to email support"* with the log path, i.e. today's process. GenieGuard never blocks the user. |
| 12 | **Exit code passthrough** | Returns the bot's exit code to the wrapper so existing behaviour is unchanged. |

### 3.3 Hang detection details

```text
every 5 s:
  if bot exited                         → finished (exit code, check log for ERROR)
  if !Process.Responding for 60 s       → HANG_UI
  if log unchanged for 5 min            → HANG_SILENT   (thresholds per bot in config)
  if same signature K=3 times in a row  → ERROR_LOOP
  if [ERROR] line seen                  → ERROR (keep running unless HANG/LOOP – bot may recover)
```

Thresholds come from a small per-bot config shipped with the task (`guard.json`), because a long
Excel step and a stuck ICON window look different.

### 3.4 Tech notes

- .NET Framework 4.8 or .NET 8 (match the bots), single `.exe`, WinForms dialog + Windows toast.
- Kill process tree: `Process.Kill(true)` on .NET 5+; `taskkill /PID <pid> /T /F` on .NET Framework.
- AWS SDK for .NET (if S3 is the channel) or `HttpClient` (if HTTPS API).
- Size: roughly 600–1,000 lines. Code-signed, so antivirus / EDR doesn't flag a tool that kills processes and uploads files.

### 3.5 GenieGuard must never get stuck with the bot (design rules)

The bot freezes because its automation runs on its own UI thread. GenieGuard is a **separate
process** with its own threads, so a frozen bot cannot freeze it. To keep it that way:

| Rule | Why |
|---|---|
| Separate process; the bot is a child process, not code loaded into GenieGuard | A blocked bot UI thread can't block GenieGuard |
| Monitoring runs on a background timer thread; GenieGuard's own UI thread only shows dialogs | GenieGuard's window stays responsive while it watches |
| Never touch the bot's window or call into it; only read process state, exit code and the log file | No automation call that could wait on a frozen window |
| `Process.Responding` checked on the background thread (it gives up after ~5 s) | A hung bot returns "not responding", not a hang in GenieGuard |
| Log file opened read-only with `FileShare.ReadWrite` | The bot can keep writing; no file lock conflicts |
| Every network call (S3 / status) has a timeout (10 s) and retries in the background | Slow network never freezes the dialog |
| GenieGuard does **not** kill the bot if GenieGuard itself crashes (no kill-on-close job) | A GenieGuard failure never stops a working bot |
| Unhandled exceptions are caught and logged; GenieGuard then just waits for the bot and passes the exit code through | Worst case = today's behaviour |
| Test cases: frozen bot, bot killed, no network, S3 slow, GenieGuard crash | Proven before the pilot (GUARDRAILS G3.5) |

---

## 4. Talking to the central agent

### 4.1 Channel options

| Option | How | Pros | Cons | Use |
|---|---|---|---|---|
| **A. S3 as mailbox** | GenieGuard writes `incidents/incoming/<run_id>/{log.txt,meta.json}`; central agent polls that prefix every 15–30 s; writes `incidents/status/<run_id>.json`; GenieGuard polls that key | Desktops **already** write to S3, so no new firewall rules | 15–60 s delay; desktops need write to one more prefix + read of status | **POC (recommended)** |
| **B. HTTPS API** | `POST /incidents` (multipart) → `GET /incidents/{run_id}` | Fast, simple to secure with Windows auth | Needs a network path from every desktop to the central host + auth | Phase 2 |

The existing S3 log poller in the POC plan stays as a **fallback** for machines that don't run GenieGuard yet.

### 4.2 Status file / response (what the user sees)

```json
{
  "run_id": "9f1c…",
  "state": "DIAGNOSED",
  "source": "rule",                       // rule | cache | history | ai
  "title": "ICON 'Alternate Assets' window did not open",
  "what_happened": "Genie waited 30 s for the ICON window during the duplicate check and it never appeared. 2 securities were affected.",
  "what_to_do": ["Close any ICON pop-up or message box", "Make sure ICON is not frozen", "Click Rerun"],
  "rerun_safe": true,
  "ticket_recommended": false,
  "template_url": null,
  "known_issue": null                     // e.g. "GEN-123 – ICON slow since 09:00, being fixed"
}
```

Dialog:

```
┌ Genie Support ─────────────────────────────────────────────┐
│ ⚠  ICON 'Alternate Assets' window did not open              │
│ Genie waited 30 s for the window during the duplicate check │
│ and it never appeared. 2 securities were affected.          │
│                                                             │
│ What to do:                                                 │
│  1. Close any ICON pop-up or message box                    │
│  2. Make sure ICON is not frozen                            │
│  3. Click Rerun                                             │
│                                                             │
│ Source: known issue (verified)                              │
│        [ Rerun ]   [ Raise ticket ]   [ Close ]             │
└─────────────────────────────────────────────────────────────┘
```

### 4.3 Who reviews what (human-in-the-loop)

| Diagnosis source | Shown to user as | Ticket |
|---|---|---|
| Rule or previously approved answer | "Known issue (verified)" | Only if the user clicks **Raise ticket**, or it repeats |
| Similar past ticket (FAISS ≥ 0.85) | "Similar past issue: GEN-123" | Same |
| LLM | "Suggested by AI – not yet verified" (or held for Prod Support review, per governance decision D10/M12) | User reviews the pre-filled template, adds comments, submits → Jira |

After a ticket is resolved, Prod Support approves the root cause once → it becomes a verified
answer for **every** user hitting the same error (0 tokens from then on).

### 4.4 Offline / instant rules on the desktop

`rules.yaml` (the known-error table from the POC plan, without any sensitive data) is shipped with the
task. GenieGuard matches it locally and shows the advice **instantly**, then still sends the
incident package so the central side can count occurrences, detect widespread issues and update
the advice. Changes to rules reach users with the next task download.

---

## 5. End-to-end flow

```mermaid
sequenceDiagram
    actor U as User
    participant W as Wrapper.bat
    participant G as GenieGuard.exe
    participant B as Bot.exe
    participant S as S3 (mailbox)
    participant A as Central AI Agent
    participant J as Jira / Mailbox

    U->>W: start task
    W->>G: GenieGuard --bot Bot.exe
    G->>B: start child process (run_id)
    B-->>G: local log lines
    Note over G: ERROR seen / Not Responding / error loop
    G->>U: "Genie seems stuck – stop and get help?"
    U->>G: Yes
    G->>B: stop process tree
    G->>U: toast "Checking what happened…" (+ instant local rule advice if matched)
    G->>S: incidents/incoming/run_id (log + meta)
    A->>S: poll incoming (15–30 s)
    A->>A: parse → mask → signature → cache / rules / FAISS / LLM
    A->>S: incidents/status/run_id.json
    G->>S: poll status
    G->>U: dialog: what happened, what to do, [Rerun] [Raise ticket]
    alt Rerun (rerun_safe)
        U->>G: Rerun
        G->>B: relaunch, linked to run_id
    else Raise ticket
        U->>G: review pre-filled template + comments, Submit
        G->>S: incidents/submitted/run_id.json
        A->>J: create Jira ticket (masked log) + email support mailbox
        A->>S: status: ticket GEN-456
        G->>U: "Ticket GEN-456 raised"
    end
    Note over A,U: Later: ticket resolved → email to user / shown at next run
```

---

## 6. Masking and security on this path

- The raw log already goes from the desktop to S3 today; GenieGuard sends the same data to a
  restricted prefix, so no new class of data leaves the machine. **Masking stays central**
  (one implementation, one leak check) before the LLM, Jira and email – as in the POC plan §5.
- The **status file contains masked text only** (it's shown on screen and could be screenshotted / forwarded).
  Exception: the user's own run details may be re-shown to that user if InfoSec agrees (M11).
- User identity (Windows user, machine, UPN) is used for routing the answer and email only – never sent to the LLM.
- S3 permissions for desktops: **write-only** to `incidents/incoming/` and `incidents/submitted/`,
  **read** only `incidents/status/<own run_id>` (unguessable GUID). No list permission.
- GenieGuard is code-signed; no AI platform or Jira credentials on desktops.

---

## 7. Changes to the POC plan

| Area | Change |
|---|---|
| Intake | Primary: GenieGuard incident packages via S3 mailbox (15–30 s polling of `incidents/incoming/`). Fallback: existing log poller. |
| Parser | `run_id`, user, machine, bot, version, exit code, failure type come from `meta.json` (no guessing run boundaries / settle time). |
| Hung runs | Now in scope (HANG_UI, HANG_SILENT, ERROR_LOOP). |
| Human-in-the-loop | The **end user** reviews the pre-filled template (as in the To-Be diagram); Prod Support approves root causes after resolution. |
| Self-healing | Assisted rerun by GenieGuard (user clicks Rerun) – possible in the POC without a bot API. |
| Phases | New work stream **GenieGuard** (Genie C# developer, ~2–3 weeks, parallel to Phases 1–4); E2E in Phase 6 adds desktop tests on 2–3 pilot machines. |

### 7.1 GenieGuard work plan

| Week | Task |
|---|---|
| 1 | Wrapper change, child-process launch, exit-code passthrough, local log tailing, `guard.json` |
| 2 | Error / hang / loop detection, stop-with-consent, incident package upload, local rules match |
| 3 | Status polling, result dialog, Rerun, Raise-ticket form, fallback to email, code signing |
| Pilot | Roll out with the task download to pilot users; feature flag in `guard.json` to switch off instantly |
