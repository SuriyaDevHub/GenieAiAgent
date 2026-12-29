# GenieGuard – requirements for the Genie team

Dec 16, 2026 · Genie Pulse team · editable copy: Claude doc "GenieGuard – requirements for the Genie team"

## Purpose and scope

GenieGuard is a small Windows companion program that starts each Genie bot task, notices when it fails or hangs, and connects the user to Genie Pulse, the AI L1 production support service. This document states what GenieGuard must do and the exact interface it must use. How it is built and how it fits into the existing Genie code is for the Genie team to design.

- **In scope:** watching a bot run, collecting its log, handing failures to Genie Pulse, showing the answer to the user, the user's choices (rerun, raise a ticket), and reporting the rerun result.
- **Not in scope:** any AI, log analysis, personal-data masking, Jira or email. Genie Pulse does all of that on the server.
- **Requirement words:** MUST = needed for the pilot; SHOULD = wanted, may follow after the pilot; MAY = optional.
- **Pilot target:** working in UAT by 2027-01-20, so the end-to-end flow can be shown before the POC deadline of 2027-01-30.

## Background

Today a failed run reaches support late or not at all, because the bot log is uploaded to S3 only at the end of a run.

- **How Genie runs today:** the user runs a batch file. It downloads the wrapper, which shows the user's task list. The chosen task's .exe and files are downloaded to the C: drive and the bot starts.
- **Logs:** the bot writes its log line by line in the task folder and uploads it to S3 (`BOT_LOG/<bot>/<task>/<year>/<month>/<employee no>_Log_<date time>.txt`) when the run ends.
- **What goes wrong:**
  - When the bot hangs, the WinForms window freezes (the automation runs on the UI thread) and the log never reaches S3. Support never sees the failure.
  - The user has to notice the failure, fill in a support template by hand and email it.
  - Many reported "bot issues" are really a system or API that was down.
  - A rerun cannot be linked to the run it repeats, so nobody can tell whether the advice worked.
- **Genie Pulse today** reads the uploaded logs from S3 on a timer, diagnoses them and drafts tickets. It already accepts GenieGuard uploads through the mailbox in this document; it is waiting for GenieGuard to send them.

## Who does what

GenieGuard only watches, uploads and shows; every decision is made by Genie Pulse.

| Area | Genie team (GenieGuard, wrapper, bot) | Genie Pulse team (server) |
| --- | --- | --- |
| Starting a task | Wrapper starts GenieGuard, GenieGuard starts the bot | – |
| Detecting a failure | Exit code, error lines in the log, hang, crash | – |
| Run ID and rerun link | Creates the run ID; marks a rerun with the earlier run ID | Links reruns to incidents |
| Sending the failure | Uploads log and run details to the S3 mailbox | Picks them up within 15–30 s |
| Diagnosis and advice | – | Masking, rules, knowledge base, AI, known issues, outages |
| Showing the answer | Window with the message, steps and buttons | Writes the answer file |
| Tickets | Sends the user's ticket request | Jira ticket, emails to the user and L2 |
| Rerun | Runs it when allowed; reports the result | Decides whether a rerun is safe and allowed |
| S3 access | Gets credentials the way the bot does today (Genie server passkey) | Agrees the folder limits with the cloud team |
| Packaging | Signing, antivirus allow-list, shipping with the task download | – |

## Functional requirements

Thirty-one requirements; FR-1 to FR-13, FR-20 to FR-23, FR-25 and FR-26 are needed for the pilot.

![GenieGuard in every scenario](images/genieguard-scenarios.png)

Every run passes through these five stages; a clean exit stops after stage 2, and shadow-mode or unattended runs show no window in stages 4 and 5.

| ID | Requirement | Priority |
| --- | --- | --- |
| FR-1 | The wrapper lists the user's **bots**. When the user opens one, the wrapper copies its files to the PC as today and hands the bot to GenieGuard, which starts it as a child process. The bot then shows its own task list; the user picks and runs tasks inside it. Several bots, and several windows of the same bot, may be open at once. | MUST |
| FR-2 | Create a unique run ID for every **task run** (each task the user runs inside a bot window) (allowed characters: letters, digits, `_`, `-`; 8 to 64 long; starts with a letter or digit). A GUID without braces works. | MUST |
| FR-3 | Record the run details: bot, task, bot version, employee number (Windows/AD login), machine, attended or unattended, start and end time, exit code. | MUST |
| FR-4 | Treat a run as failed when any of these happen: non-zero exit code; an `[ERROR]` or `[FATAL]` line in the log; the process crashes or is killed; the run hangs (FR-5). Exception: a run that logged its completion line (`Bot Run Completed` / `Bot Run Partially Completed`) with no `[ERROR]` line is not a failure, whatever its exit code – data warnings reach Genie Pulse in the bot's own BOT_LOG upload. | MUST |
| FR-5 | Detect a hang: no new log line **and no CPU or disk activity** of the bot or the programs it started (Excel, the ICON client …) for a time set per task (default 30 minutes). A bot that is still busy is **never** stopped, however long its log is silent (FR-25). The window freezing on its own does not count: Genie bots work on the UI thread, so a busy bot looks frozen too. | MUST |
| FR-6 | On a hang, stop the bot: attended runs first show a 60-second notice the user can cancel; unattended runs stop at once. Stopping means ending the bot's process tree, never GenieGuard's own. | MUST |
| FR-7 | On failure, upload the log and run details to the S3 mailbox (interface section) within 30 seconds, including the part of the log written so far when the bot hangs or crashes. | MUST |
| FR-8 | Track the last step: the most recent step line from the log, and whether a write step (records created or saved in ICON or another system) was reached before the failure. The Genie team supplies the write-step lines per task. | MUST |
| FR-9 | Wait for the answer file and show it to the user (user experience section). Show "Checking the problem…" while waiting; after 2 minutes with no answer, offer "Email support". | MUST |
| FR-10 | Let the user raise a ticket from the answer window, with an optional comment and urgency; send it as a ticket request file. Do not offer it when the answer says no ticket is needed. | MUST |
| FR-11 | Rerun: when the user clicks Rerun (or the answer allows an automatic rerun), start the same task again with a new run ID and `parent_run_id` = the failed run. Never rerun when the answer or the kill switch says no. | MUST |
| FR-12 | Report the rerun result as an outcome file: succeeded, failed again, or not rerun. | MUST |
| FR-13 | Keep working when Genie Pulse or S3 cannot be reached: the bot runs as normal, the window says the service is unavailable and offers "Email support". Retry the upload in the background. | MUST |
| FR-20 | Fix ready: when the wrapper starts (and at least every 30 minutes while it runs), re-read `status/<run_id>.json` for this user's failed runs of the last 14 days that were not rerun successfully. When `state` is `FIX_READY` (L2 moved the ticket to In Testing or Done), show a notice with the new `title`, `message` and a Rerun button, then rerun and report the outcome as in FR-11 and FR-12. Show each notice once per run. | MUST |
| FR-21 | Ticket already raised: after the user raises a ticket, keep re-reading `status/<run_id>.json` until `ticket.key` appears and show `ticket.message` ("Ticket raised – GIAT-xx …"). When the answer's `ticket.action` is `add_me` (another user's ticket for the same problem is already open), show `ticket.message` ("Ticket already raised – GIAT-xx …") and an **Add me to GIAT-xx** button instead of Raise ticket; clicking it sends the normal ticket request (FR-10) and Genie Pulse adds the user's employee number to the ticket's Users Affected. The open answer window picks this up by itself (same re-read as FR-20). | MUST |
| FR-22 | Per task, never blocking: keep open failures per bot **and task** (a bot with several tasks has one per task; an outage applies to every task that uses the system). Starting a task that has an open ticket shows a notice only (`ticket.message`, **Run anyway**, **Check for update**) – never block it, and never block other tasks. **Check for update** re-reads `status/<run_id>.json` of every open failure at once. A clean run of that task is its rerun (outcome `success`); a failed run is uploaded with `parent_run_id` = the open failure. When `ticket.state` is `already_on`, show `ticket.message` with no Raise ticket / Add me button. | MUST |
| FR-25 | Long runs: when the log has been silent for the long-run time (default 15 minutes) but the bot or its child processes are still using the CPU, the run is a long run – large inputs can take 1–2 hours. Do not stop it and show the user nothing new. Read the limits per bot task from `status/dependencies.json` → `long_run` (`default` plus `tasks["<bot>\|<task>"]`: `long_after_min`, `hang_idle_min`, `report_every_min`) before each start, so L2 can change them without a release. | MUST |
| FR-26 | Run reports (Run monitor): for **every** run, write `incidents/watch/<run_id>.json` (below) at the start (`phase` = `started`), every `report_every_min` (default 5 minutes) while it runs (`running`, `waiting` while a form waits for the user – FR-28 –, or `long_run` / `quiet` once it is a long run), and once at the end (`completed`, `partial`, `cancelled`, `failed` or `hung`), rewriting the same file. When the run ends in an error or hangs, also upload `log.txt` + `meta.json` as usual with the **same run ID** – Genie Pulse joins them. A report that cannot be sent is skipped (the next replaces it); it never affects the bot. Genie Pulse shows every run to L2 only (live, per bot and task, per user, history – kept 90 days); users are never contacted about it. | MUST |
| FR-27 | One GenieGuard per signed-in user session watches **every** bot window that user opens through the wrapper – different bots, or the same bot opened twice. Each window is watched independently (its own process tree, CPU, task runs, limits, uploads and answer windows), so a hang stops only that window. GenieGuard closes itself shortly after the last bot window is closed. | MUST |
| FR-29 | Generic across bots and tasks: GenieGuard has no code for any particular bot or task. A **new log file** written under the bot's folder by a window is a new task run; the bot and task names come from the log's **first lines** (`<Bot> PROD Bot triggered`, `Task : <name>`), else the log's folder name. The run ends at its end line (`Bot Run Completed` / `Partially Completed` / `Cancelled`), or when the bot is quiet and idle for a short time after an `[ERROR]` line (back at its task list), or on a hang, or when the bot ends in the middle of a task (crash). A bot sitting at its task list is **not** a run and is never treated as hung. When the same bot is open twice, a log file belongs to the window whose process has it open (Windows Restart Manager, read-only); if no process holds it open, to the window of that bot that is not running a task. How to read a bot's log (log file pattern, first-line patterns, quiet time after an error) comes from `status/dependencies.json` → `bots`, with defaults that fit today's bots; L2 changes them in Genie Pulse without a release. | MUST |
| FR-30 | Rerun: the task is chosen inside the bot, so GenieGuard does not start it. **Rerun** in the answer window relaunches the wrapper (or brings it forward) with a note: "Run <task> again: open <bot> and pick it". The user's next run of that task, in any window of that bot, is reported as the rerun (`parent_run_id`, outcome file – FR-11, FR-12). A bot that was stopped after a hang is opened again the same way. | MUST |
| FR-31 | Bots open (L2 only): write `incidents/sessions/<employee no.>.json` – the bot windows this user has open, each with the task it is running or none – on every change and every 2 minutes, and an empty list when GenieGuard closes. Genie Pulse shows it on the Run monitor; users are never contacted about it. | SHOULD |
| FR-28 | Waiting for the user is not a hang. Some tasks show a form (drop-downs, dates, a file list) and wait for the user. Such a bot is silent **and** idle, but its window still answers Windows. Before stopping a silent, idle bot, check its visible windows (and those of the programs it started) with `IsHungAppWindow` / `Process.Responding`: when at least one answers, the run is **waiting for the user** – report `phase` = `waiting`, never stop it, and send no team e-mail. Only silent + idle + **not responding** is a hang (FR-5). Optional, for a later bot release: the bot may write `[INFO] : Waiting for user input: <form>` when it shows a form – GenieGuard then also knows without asking Windows. When the user presses **Cancel** on the task's own form, the bot ends with `Bot Run Cancelled` and no `[ERROR]` line: not a failure (`phase` = `cancelled`), and a cancelled rerun is **not** reported as a rerun result. | MUST |
| FR-23 | Pending failures from Genie Pulse: at start-up and just before each task, read `incidents/users/<employee no.>/open.json` (one entry per bot + task: `run_id`, `phase` = `waiting_rerun` / `ticket` / `fix_ready` / `with_support`, `ticket`, `message`). If the task about to start has an entry, show `message` (info only, never block) and treat this run as the rerun of that `run_id`: a clean run → outcome `success` for it; a failure → upload with `parent_run_id` = it. Works even when the PC has no local record (window closed, PC replaced). | MUST |
| FR-14 | Before starting a task, read the shared status file; when a system the bot uses is down, warn the user and let them choose to wait or run anyway. | SHOULD |
| FR-15 | Report a clean run that follows a failed one (no error) as an outcome, so Genie Pulse can close the incident. | SHOULD |
| FR-16 | Unattended runs: no window; the failure is uploaded and a ticket is requested automatically when the answer says so. | SHOULD |
| FR-17 | Keep a small local log of GenieGuard's own actions (no bot log content) for troubleshooting, kept for 14 days. | SHOULD |
| FR-18 | Attach a screenshot of the bot window on failure. It may show personal data, so it is sent only after Genie Pulse supports it; never sent to the AI. | MAY |
| FR-19 | Upload the log during the run as well (for example every 60 seconds), so even a machine that is switched off leaves a trace. | MAY |
| FR-22 | "Was this helpful?" Yes / No in the answer window. | MAY |
| FR-33 | Watch the wrapper's own log. The wrapper writes one log per bot launch in `C:\GenieWrapper_<ENV>\<bot>_<date time>.txt` (e.g. `C:\GenieWrapper_UAT\`), line by line in the bot-log format, before the bot exists – so a refused bot download, an unreachable Genie server or a failed copy never reaches a bot log. As today the wrapper starts GenieGuard; it must do so **before** the bot download. GenieGuard watches that folder for new files (and new lines) of the signed-in user (the `Logged in user` line) and, on an `[ERROR]`, uploads the launch as a failed run through the mailbox: new run ID, `bot` = the selected bot, `task` = "" , `failure_type` = `WRAPPER`, `log.txt` = that launch's lines only. It shows the answer as for a bot failure (for an access refusal: **Request access** only). Each file is reported once; files older than 10 minutes when GenieGuard starts are ignored. The wrapper also keeps uploading its log to the log bucket (`Wrapper_logs/<bot>/<year>/<month>/<file>`); Genie Pulse reads that folder too and does not count a launch GenieGuard already reported. | MUST |
| FR-32 | Request access. When the answer has an `access` block (`{"needed": "...", "can_request": true}`), show **Request access** instead of *Raise ticket* and no Rerun. A click writes `incidents/submitted/<run_id>.json` as for a ticket; Genie Pulse sends it to the Genie team's Jira as an access request. The status file then carries `access.message` ("Access requested – KEY…" or "Access already requested – KEY") – show it. The wrapper's own refusals (bot download, task download) must reach Genie Pulse like any failure: upload a log whose `[ERROR]` line names the refusal, e.g. `Genie.Wrapper.BotAccessException: Bot download refused – user is not entitled to bot 'IM' (403 Forbidden).` | MUST |
| FR-24 | PC time zone: add the PC's UTC offset (`"utc_offset": "+05:30"`) or Windows/IANA zone name (`"tz"`) to `meta.json`, or send `started_at` / `ended_at` with the PC's own offset as shown above. Only if it is easy – without it Genie Pulse works the zone out from the last log line and the S3 upload time, or uses the bot's default zone. | MAY |

## Interface with Genie Pulse

GenieGuard and Genie Pulse talk only through files in one S3 bucket (the service bucket, not the bot log bucket); no direct network connection is needed for the pilot. Genie Pulse checks for new files every 15–30 seconds. Every key below starts with the environment prefix (for example `uat/`), set in configuration.

![GenieGuard and Genie Pulse file exchange](images/genieguard-file-exchange.png)

```mermaid
flowchart LR
    PC["User's PC<br/>GenieGuard watches the bot,<br/>uploads the failure, shows the answer"]
    GP["Genie Pulse server<br/>checks every 15-30 s, masks,<br/>diagnoses, raises tickets, writes the answer"]
    subgraph S3["S3 service bucket (after the environment prefix)"]
        D["0 Before each start: systems down<br/>status/dependencies.json"]
        I["1 Failure: log.txt, then meta.json<br/>incidents/incoming/&lt;run_id&gt;/"]
        A["2 Answer for the user<br/>incidents/status/&lt;run_id&gt;.json"]
        T["3 User raises a ticket<br/>incidents/submitted/&lt;run_id&gt;.json"]
        O["4 Rerun result<br/>incidents/outcome/&lt;run_id&gt;.json"]
    end
    GP --> D --> PC
    PC --> I --> GP
    GP --> A --> PC
    PC --> T --> GP
    PC --> O --> GP
```

GenieGuard writes three kinds of file and reads two; Genie Pulse does the reverse, so neither side ever calls the other directly.

| Folder and file | Written by | When | Content |
| --- | --- | --- | --- |
| `incidents/incoming/<run_id>/log.txt` | GenieGuard | On failure, **first** | The bot log as written so far (UTF-8 or UTF-16), up to 20 MB; the end of the log if larger |
| `incidents/incoming/<run_id>/meta.json` | GenieGuard | On failure, **after** log.txt | Run details (below). Its arrival tells Genie Pulse the upload is complete |
| `incidents/status/<run_id>.json` | Genie Pulse | 15–60 s after the upload | The answer to show the user (below) |
| `incidents/submitted/<run_id>.json` | GenieGuard | User clicks "Raise ticket" | Ticket request (below) |
| `incidents/outcome/<run_id>.json` | GenieGuard | After a rerun, or when the user declines | Rerun result for the failed run (below) |
| `incidents/sessions/<employee no.>.json` | GenieGuard | On every change and every 2 minutes | Bot windows open on the PC (FR-31) |
| `incidents/watch/<run_id>.json` | GenieGuard | Every few minutes while a run is long; once more at the end | Long-run report (FR-26, below) – rewritten, not a new file each time |
| `incidents/users/<employee no.>/open.json` | Genie Pulse | Within about a minute of any change | The user's open failures per bot + task (FR-23) |
| `status/dependencies.json` | Genie Pulse | On every change | Systems that are down, pilot mode, rerun kill switch |

Rules for every file:

- JSON files are UTF-8, at most 64 KB, and `run_id` inside must match the file or folder name. A file that breaks these rules is rejected and logged by Genie Pulse.
- Files are written once and never changed (except the long-run report, which is rewritten); a new attempt uses a new run ID.
- GenieGuard needs write access to `incidents/incoming/`, `incidents/watch/`, `incidents/submitted/`, `incidents/outcome/` and read access to `incidents/status/`, `incidents/users/` and `status/`. Nothing else.

### meta.json (GenieGuard → Genie Pulse)

```json
{
  "run_id": "6f1c2a9e4b7d4e0f9a21c3d4e5f60718",
  "parent_run_id": null,
  "bot": "IM",
  "task": "DMDS Bond Set-up",
  "bot_version": "4.2.1",
  "user_id": "90000001",
  "machine": "PC-EXAMPLE-01",
  "mode": "attended",
  "failure_type": "ERROR_EXIT",
  "exit_code": 1,
  "last_step": "Saving to ICON",
  "write_step_reached": true,
  "started_at": "2027-01-12T09:01:02+00:00",
  "ended_at": "2027-01-12T09:04:40+00:00",
  "utc_offset": "+00:00"
}
```

- `mode`: `attended` or `unattended`. `parent_run_id`: the failed run this run repeats, else null.
- `failure_type`: `ERROR_EXIT` (non-zero exit or error line), `ERROR_LOOP` (the same error over and over), `HANG`, `CRASH`, `KILLED` (stopped by the user or GenieGuard).
- Times in ISO 8601 with offset. `utc_offset` (optional, FR-24): the PC's offset from UTC, so L2 can see the time the user saw on their own PC. All values are sent as found; Genie Pulse masks personal data before anything leaves the server.

### status/\<run\_id>.json (Genie Pulse → GenieGuard)

The fields GenieGuard uses; other fields may appear and must be ignored.

| Field | Meaning | GenieGuard shows or does |
| --- | --- | --- |
| `state` | `DIAGNOSED` at first; `FIX_READY` once L2 has a fix for the user to check (Jira In Testing or Done). It can go back if L2 takes the fix back | FR-20: "A fix is ready – please run the task again" notice with Rerun |
| `title`, `message` | Plain-language summary for the user | Heading and text of the window |
| `user_steps` | Up to 5 steps | Numbered list |
| `owner` | Who fixes it ("You (your PC)", "Owning team of the system", …) | "Who fixes this" line |
| `ai_generated` | true when the AI wrote it and no person approved it yet | Label "AI suggestion – not verified" |
| `rerun.allowed`, `rerun.mode`, `rerun.delay_s`, `rerun.reason` | Mode `auto` (GenieGuard reruns after `delay_s`), `offer` (Rerun button), `on_recovery` (wait until the system is back), `none` | Rerun button or countdown; reason when not allowed |
| `ticket.recommended`, `ticket.auto_submit`, `ticket.key` | Whether to offer a ticket; submit it without asking (unattended); an existing ticket the user joins | "Raise ticket" button, or "Known issue GIAT-78 – support is on it" |
| `ticket.state`, `ticket.action`, `ticket.message` | `raised` / `linked` (this user is on the ticket), `already_on` (the same error again for a user already on the open ticket – nothing to report) or `already_raised` (someone else's ticket is open); `add_me` or `none`; the sentence to show (FR-21, FR-22) | "Ticket already raised – GIAT-78" with an **Add me to GIAT-78** button |
| `dependency_incident` | A system that is down, with its name | Outage banner |
| `kill_switch.auto_rerun` | false = never rerun automatically | Overrides `rerun.mode = auto` |
| `shadow` | true = pilot in shadow mode | Show nothing to the user; keep today's behaviour |
| `support.fallback` | Text for the fallback | "Email support" text |

### submitted/\<run\_id>.json (GenieGuard → Genie Pulse)

```json
{ "run_id": "6f1c2a9e4b7d4e0f9a21c3d4e5f60718", "user_id": "90000001", "comments": "Blocked on today's bond set-up", "urgency": "urgent" }
```

`urgency`: `normal` or `urgent`. `comments`: free text from the user, up to 2,000 characters.

### outcome/\<run\_id>.json (GenieGuard → Genie Pulse)

The file is named after the **failed** run, not the rerun.

```json
{ "run_id": "6f1c2a9e4b7d4e0f9a21c3d4e5f60718", "result": "success", "rerun_run_id": "8a0d3b7c1e2f4a5b9c6d7e8f90a1b2c3", "trigger": "user", "exit_code": 0 }
```

- `result`: `success` (the rerun ran without error), `failed` (it failed again), `not_rerun` (the user declined or closed the window), `clean_run` (the next normal run of the task went fine).
- `trigger`: `user`, `auto` or `next_run`.

### status/dependencies.json (Genie Pulse → every GenieGuard)

Read before each task starts (FR-14). Lists each system with `name`, `status` (`OK`, `SUSPECTED`, `OPEN`), `message`, `eta` and `used_by_bots`, plus `pilot_mode`, `kill_switch` and `long_run` (FR-25):

```json
"long_run": {
  "default": { "long_after_min": 15, "hang_idle_min": 30, "report_every_min": 5, "hard_limit_min": 180, "lost_after_min": 15 },
  "tasks": { "IM|Corporate Actions Load": { "hang_idle_min": 60 } }
}
```

### watch/\<run\_id>.json (GenieGuard → Genie Pulse, long runs)

```json
{
  "schema": 1, "run_id": "6f1c2a9e4b7d4e0f9a21c3d4e5f60718",
  "bot": "IM", "task": "DMDS Bond Set-up", "bot_version": "4.2.1", "user_id": "4529001", "machine": "PC-0042",
  "mode": "attended", "started_at": "2026-12-22T09:02:11+05:30", "utc_offset": "+05:30",
  "updated_at": "2026-12-22T10:28:40+05:30",
  "phase": "long_run",
  "minutes_running": 86.5, "silent_minutes": 33.0, "busy": true, "cpu_seconds_recent": 281.4,
  "lines": 14, "last_step": "Creating ICON records", "progress": "18000 / 20000",
  "processes": ["IM", "EXCEL"]
}
```

- `phase`: `long_run` (busy), `quiet` (silent and no activity – may be stuck; after `hang_idle_min` it is a hang, FR-5) or `completed` (the final report of a clean run).
- `busy` / `cpu_seconds_recent`: CPU used by the bot **and its child processes** since the last report.
- `progress`: from the last `Processed N / total` log line, if the bot writes one (optional; see the log-format document). Empty otherwise.
- Genie Pulse e-mails the team (never the user) once when a run passes `hard_limit_min`, once when it goes quiet, and once when reports stop for `lost_after_min` (PC off, user logged off).

## User experience

The users are business operations staff, not technical people: every screen must say in plain words what happened, what to do and who is handling it.

- **UX-1 Normal run:** nothing changes for the user. A small tray icon or status line MAY show that GenieGuard is watching.
- **UX-2 Failure:** a window opens on top of the bot, even when the bot window is frozen. It shows, in this order:
  1. Heading and message from the answer.
  2. A label when the answer is an AI suggestion that no person has approved yet.
  3. The numbered steps.
  4. "Who fixes this".
  5. Buttons: Rerun (when allowed), Raise ticket (when offered), Email support, Close.

  **One window per failure:** the same window opens at once as "Checking the problem…" (UX-7), turns into the answer when it arrives, and after Raise ticket or Request access stays open to show the ticket number – never a separate waiting window. The answer text MUST be selectable and copyable (a **Copy text** button plus Ctrl+C), so the user can paste the steps or the reference into an email or chat.
- **UX-3 Known issue or outage:** when the answer says a ticket already exists or a system is down, show "Known issue GIAT-78 – Genie support is working on it, no need to report it" and no Raise ticket button.
- **UX-4 Records already created:** when a write step was reached, show a warning before Rerun: "Some records may already be created in ICON – check them before running the task again." No automatic rerun in that case.
- **UX-5 Raise ticket:** a short form with the answer's summary already filled in (read only), a comment box and Normal / Urgent. After sending: "Ticket requested – you will get an email with the ticket number."
- **UX-6 Automatic rerun:** a visible countdown ("Running the task again in 2:00") with a Cancel button.
- **UX-7 No answer yet / service down:** "Checking the problem…" with a progress indicator; after 2 minutes, or when Genie Pulse cannot be reached, show "Email support" and keep checking in the background.
- **UX-8 Shadow mode:** during the pilot's shadow phase the user sees today's behaviour only; GenieGuard still uploads the failure.
- **UX-9 Unattended runs:** no window at all (FR-16).
- **UX-10 Accessibility:** readable at 125% Windows scaling, keyboard operable, no colour-only meaning.

The window text comes from Genie Pulse; GenieGuard must not change or shorten it, apart from line wrapping.

## Non-functional requirements

The most important rule: GenieGuard must never be the reason a bot run fails or freezes.

| ID | Area | Requirement |
| --- | --- | --- |
| NFR-1 | Stability | GenieGuard runs as its own process, separate from the bot. Its window and checks stay responsive when the bot hangs or crashes. Watching, uploading and waiting run in the background, never on its UI thread. |
| NFR-2 | Stability | If GenieGuard itself fails, the bot keeps running and the bot's own S3 upload still happens as today. |
| NFR-3 | Footprint | Under 1% CPU and 100 MB memory while watching. The log is read without locking it, so the bot can keep writing. |
| NFR-4 | Timing | Failure detected within 10 seconds of the exit or error line; upload started within 30 seconds. |
| NFR-5 | Personal data | The log and run details go only to the service bucket over HTTPS. GenieGuard never sends them anywhere else, never shows another user's data and deletes its local copies after a successful upload. Masking is done by Genie Pulse. |
| NFR-6 | Credentials | S3 credentials are fetched from the Genie server with the passkey, as the bot does today; never stored in config files, logs or the task folder. Keys limited to the folders in the interface section. |
| NFR-7 | Network | TLS certificate checks always on. A proxy follows the Windows settings. |
| NFR-8 | Robustness | Uploads retry with back-off for up to 24 hours and survive a restart of GenieGuard (pending uploads kept on disk). Status files that are missing, late or malformed never crash it. |
| NFR-9 | Security | Code-signed .exe. The Genie team requests the antivirus allow-list entry, because a program that stops processes and uploads files may be flagged. |
| NFR-10 | Compatibility | Windows 11; same .NET version as the bots unless the Genie team decides otherwise. No admin rights needed. |
| NFR-11 | Deployment | Shipped in the same task download as the bot (confirmed possible). GenieGuard's version shown in its window and its own log. |
| NFR-12 | Supportability | GenieGuard's own log (FR-17) holds its actions and errors only, never bot log lines or personal data. |

## Configuration

All settings live in one file shipped with the task download, except credentials (NFR-6).

| Setting | Example | Notes |
| --- | --- | --- |
| Environment prefix | `uat/` | Starts every S3 key; `prod/` in production |
| Service bucket | (from the Genie server) | Not the bot log bucket |
| S3 endpoint | (from the Genie server) | Same as the bot uses today |
| Long-run and hang limits per task | 15 / 30 minutes | Read from `status/dependencies.json` (FR-25); this value is only the fallback |
| Answer wait before "Email support" | 2 minutes |  |
| Support email address | Genie support mailbox | Used by "Email support" |
| Write-step lines per task | "Creating ICON record", "Saving to ICON" | Supplied by the Genie team; the same list is entered in Genie Pulse |
| Status-file check interval | 5 seconds while waiting |  |
| Feature switch | on / off | Turns GenieGuard's window off without a new release; the bot then runs exactly as today |

## Out of scope and design choices for the Genie team

The requirements say what is needed; these choices are left to the Genie team.

**Out of scope for GenieGuard:** any AI or log analysis, masking of personal data, Jira, email to support or users, user lookups, and any change to what the bot automates.

**For the Genie team to decide and tell Genie Pulse:**

- How the wrapper starts GenieGuard and passes the task, mode and employee number.
- How hang detection is done, as long as FR-5 and FR-25 hold: log silence alone is not enough, because large inputs keep a bot busy and silent for hours. The reference uses CPU time of the bot's process tree (`Process.TotalProcessorTime` plus `Win32_Process.ParentProcessId` for child processes).
- How unattended runs are recognised (a wrapper flag, a scheduler setting or something else).
- Whether the bot is also changed to run its automation off the UI thread. This would stop the frozen window but is not required for GenieGuard.
- Window technology and layout, within the user-experience rules.
- Whether GenieGuard and the bot share one release or ship separately.
- Which bots and tasks get GenieGuard first. Suggested: all IM tasks for the pilot.

## Acceptance tests

GenieGuard is accepted for the pilot when these fourteen scenarios pass in UAT against Genie Pulse, each checked in the Genie Pulse console.

| # | Scenario | Expected result |
| --- | --- | --- |
| 1 | Task runs without error | No window; no upload; bot behaves exactly as today |
| 2 | Bot exits with an error line | Upload within 30 s; answer shown within 60 s; incident visible in Genie Pulse with the right bot, task, user and run ID |
| 3 | Bot hangs (no log line for the timeout) | Hang detected; notice shown; bot stopped; partial log uploaded with `failure_type` HANG |
| 4 | Bot process killed in Task Manager | Detected as CRASH or KILLED; partial log uploaded |
| 5 | System down (outage declared in Genie Pulse) | Outage banner; no Raise ticket; rerun waits for recovery |
| 6 | Known issue with a Jira ticket | "Known issue GIAT-xx" shown; no Raise ticket |
| 7 | User clicks Raise ticket | Ticket request appears in Genie Pulse; the user is emailed the ticket number |
| 8 | User clicks Rerun and the rerun succeeds | New run carries `parent_run_id`; outcome `success`; the incident shows "rerun succeeded" |
| 9 | Write step reached before the failure | Warning shown; no automatic rerun |
| 10 | S3 or Genie Pulse unreachable | Bot unaffected; "Email support" offered; upload sent once the connection is back |
| 11 | Two different tasks run at once | Two GenieGuards, separate run IDs, no mix-up of logs or answers |
| 11b | A task shows its form and the user leaves it open past the hang limit; later presses Run; another time presses Cancel | Never stopped: the Run monitor shows **Waiting for the user** (FR-28); after Run the task continues normally; Cancel ends as **Cancelled** – no incident, no rerun result |
| 11a | Two different tasks started at once by the same user | Both run and are watched separately (FR-27); each appears on the Run monitor from its start report; a hang in one stops only that one |
| 12 | Large input: log silent past the long-run time while the bot is busy, then it completes | Bot not stopped; `watch/<run_id>.json` rewritten every report period; Genie Pulse shows a Long run, then Finished; nothing shown to the user |
| 13 | Long run that then fails | Same run ID uploaded as usual; the incident links to the Long run record; the user gets the normal answer |
| 14 | User has no access to the bot (wrapper download refused) or to the task (task download refused) | Answer "You do not have access to this yet" with **Request access** only; one Jira access request; clicking again from a later run shows "Access already requested – KEY"; Done in Jira emails "Access granted" |

| 15 | Wrapper fails before the bot exists (bot download refused, or Genie server unreachable) | GenieGuard (started by the wrapper before the download) uploads a `WRAPPER` run from `C:\GenieWrapper_<ENV>\<bot>_<date time>.txt` and shows the answer; the uploaded `Wrapper_logs/<bot>/…` copy of the same launch does not create a second incident |

Genie Pulse provides a UAT environment, test accounts and a way to declare test outages and known issues for these tests.

## Open questions and timeline

The Genie team is asked to answer these by 2026-12-19, so the design can be agreed before the holiday break.

- [ ] Which .NET version will GenieGuard use, and does it match the bots?
- [ ] Can the S3 keys from the Genie server be limited to the GenieGuard folders, or is a second key needed?
- [ ] How will unattended runs be flagged to GenieGuard?
- [ ] What are the write-step log lines for each IM task?
- [ ] Which tasks need a hang timeout longer than 10 minutes?
- [ ] Who in the Genie team owns GenieGuard, and who handles code signing and the antivirus request?
- [ ] Can the bot's own end-of-run upload stay as it is during the pilot, as a fallback?

Proposed plan, to be confirmed by the Genie team:

![GenieGuard plan](images/genieguard-plan.png)

```mermaid
gantt
    title GenieGuard is tested in UAT ten days before the POC deadline
    dateFormat YYYY-MM-DD
    axisFormat %b %d
    Requirements review   :2026-12-17, 2026-12-19
    Holiday break         :2026-12-22, 2027-01-04
    Design agreed         :milestone, 2027-01-05, 0d
    Build and S3 keys     :2027-01-05, 2027-01-15
    UAT acceptance tests  :2027-01-15, 2027-01-20
    POC deadline          :milestone, 2027-01-30, 0d
```

Building runs for about two weeks after the break, leaving ten days between the end of UAT tests and the POC deadline for fixes.
