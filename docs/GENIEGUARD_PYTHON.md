# How the Python GenieGuard works with the Genie Bot, S3 and Genie Pulse

This document explains the Python GenieGuard in the PC simulator (`tools/genie_pc_sim/genieguard.py`): what it watches, which files it reads and writes, and how Genie Pulse reacts. It is the working reference for the real GenieGuard the Genie team builds in C# (`docs/GENIEGUARD_REQUIREMENTS.md` holds the requirements, FR-1 to FR-28). The Python version behaves the same way; only the language differs.

**Who it is for:** the Genie developers, Prod Support (L2) and anyone running the POC demo.

**In one sentence:** GenieGuard is a small companion program on the user's PC. It starts each bot task, watches it from outside, reports every run to Genie Pulse through S3, and, when a run fails, shows the user Genie Pulse's answer.

---

## 1. Why a separate program?

A Genie bot can't report its own problems reliably:

- **A frozen bot can't say it is frozen.** The bots do their work on the WinForms UI thread. When that thread hangs, the bot can't write a log line, upload its log or show a message.
- **Today the log only reaches S3 at the end of the run.** A bot that hangs, or that the user kills, leaves its log on the PC only, so Prod Support never sees it.
- **The user doesn't know what to do next.** Business Ops users see a frozen window or an error and raise a ticket, even when the cause is a system outage or a locked file.

GenieGuard runs **next to** the bot, in its own process. It needs no change to the bot itself. It watches from outside (the log file, the CPU time, whether the window responds), so it keeps working when the bot is stuck.

---

## 2. The parts and who starts whom

On a real PC the user runs the batch file; the **wrapper lists their bots**; the user opens one; the wrapper copies the bot's files to the C: drive and starts it; the **bot shows its own task list**, and the user picks and runs a task there – then maybe another task in the same window. A bot can be open twice, running a different task in each window.

```
GenieBot.bat ──► Wrapper (bot list) ──copy files + request──► GenieGuard (one per signed-in user)
                                                                 │ starts and watches each bot window
                                                                 ▼
                                             Bot window (own process, own task list; the user picks a task)
                                                                 │ each task run writes a NEW log file
                                                                 ▼
                                             <bot folder>\<task>\<user>_Log_<date time>.txt
                                             first lines: "IM PROD Bot triggered" … "Task : MF Task"

GenieGuard ──HTTPS──► Genie Pulse "simulator door" ──► S3 mailbox (incidents/…)
                                                         ▲
Genie Pulse intake (polls the mailbox every few seconds) ┘ → incident, answer, Run monitor
```

| Part | File | What it does |
| --- | --- | --- |
| Launcher | `GenieBot.bat` | What users run today. Opens the wrapper. |
| Wrapper | `wrapper.py` | Sign-in, the user's **bots** (from their task menu in Genie Pulse), "copy" of the bot's files, open. Shows **Open bots**. Relaunched by GenieGuard for a rerun. |
| GenieGuard | `genieguard.py` | One per signed-in user. Starts each bot window, finds each task run from its log, watches, reports, shows answers. No code for any particular bot. |
| Bot | `bot.py` | A fake bot with its own window and task list: each task run logs in the real format, may ask for input, processes, and uploads its log at the end as today; then the bot goes back to its list. |
| Test controls | `controls.py` | Presenter / tester only: chooses what the next run runs into (scenarios); edits test users, their tasks and how each task asks for input. |
| Shared | `common.py` | Folders, settings, log format, Genie Pulse calls. |

In the **simulator** every S3 read and write goes through Genie Pulse's *simulator door* (`/api/v1/sim-pc/…`). It is protected by a 12-hour key and only works in DEV/UAT, for test users 452xxxx. The PC therefore never holds S3 keys. The **real** GenieGuard writes to the S3 mailbox directly with the access the Genie Bot already has. The file names and contents are the same.

---

## 3. A run from start to end

### 3.1 Opening a bot, and a task run starting

1. **The user picks a bot in the wrapper** and presses **Open bot**. The wrapper copies the bot's files, writes a small *request file* to `%LOCALAPPDATA%\GenieSim\<employee no.>\GenieGuard\requests\` and starts GenieGuard if it isn't running yet.
2. **GenieGuard opens the bot window** (FR-1, FR-27). Before that it reads `status/dependencies.json`: if a system this bot uses is down, the user can **Wait** or **Open anyway** (FR-14). It also reads `incidents/users/<employee no.>/open.json` and shows the user's open failures in this bot once (FR-23, information only).
3. **The bot sits at its task list.** That is not a run: nothing is reported, and it is never treated as hung.
4. **The user runs a task.** The bot writes a **new log file**. GenieGuard notices it, reads the bot and task names from its first lines (FR-29), creates a new run ID (FR-2) and sends the first **run report**: `incidents/watch/<run_id>.json` with `phase = started`.
   - **Which window wrote it?** With the same bot open twice, the log belongs to the window whose process has the file open (Windows Restart Manager, read-only). If no process holds it open, it goes to the window of that bot that isn't running a task.
   - **Is it a rerun?** If the user pressed **Rerun** for this task, or this task has an open failure in `open.json`, the run counts as its rerun (`parent_run_id`, FR-30 / FR-23).
   - **Limits:** the long-run, hang and report times for this bot task (or this bot, or the default) come from `dependencies.json` (FR-25).

### How GenieGuard reads a bot (the only per-bot knowledge)

| Setting | Default (today's Genie bots) |
| --- | --- |
| Where a task run's log is written | `**/*_Log_*.txt` under the bot's folder |
| Lines that name the bot and the task | the first 5 lines: `… IM PROD Bot triggered`, `… Task : MF Task` (else the log's folder name) |
| Bot version | `Version : Ver. 4.2.1` |
| Quiet time after an `[ERROR]` before the run counts as ended | 15 seconds |

L2 can change these per bot in **Bots & tasks → How GenieGuard reads a bot** (with a "Try it" box). GenieGuard picks them up the next time a bot is opened. A new bot needs nothing.

### 3.2 While the bot runs

Every half second GenieGuard checks:

| Signal | How | Meaning |
| --- | --- | --- |
| Log grows | file size of the run's own log file | the bot is working and saying so |
| CPU used | CPU time of the bot **and every process it started** (Excel, the ICON client …) | the bot is busy, even when its log is silent |
| Window responds | Windows `IsHungAppWindow` on the bot's visible windows | a form is waiting for the user, not frozen |
| Optional log line | `[INFO] : Waiting for user input: …` (FR-28, later) | the same, stated by the bot |

From these it decides the run's **phase**. GenieGuard rewrites the run report every few minutes (default 5) and right away when the phase changes:

| Phase | When | What GenieGuard does |
| --- | --- | --- |
| `running` | log grows or CPU busy | nothing; reports as usual |
| `waiting` | log silent, CPU idle, **window responds** (a form or file list is open) | never stops it; nothing for the user; L2 sees "Waiting for the user" |
| `long_run` | log silent for the long-run time (15 min) but CPU busy | never stops it; L2 sees a long run; team e-mail only after the hard limit or if it goes quiet |
| `quiet` | a long run whose CPU has gone idle | keeps watching |
| hung | log silent **and** CPU idle **and** window not responding, for the hang time (30 min) | stops the bot and its child processes, then treats the run as a failure (`HANG`) |

> A Genie bot that works hard on the UI thread *looks* frozen to Windows, but its CPU is busy, so it is a long run. A bot waiting on a form uses no CPU, but its window still responds, so it is waiting. Only a bot that is silent, idle **and** unresponsive is stuck.

### 3.3 End of a task run

The bot usually stays open, so GenieGuard decides from the log when a run is over (FR-29), and classifies it (same rules in Python, C# and Node):

| What GenieGuard sees | Result | Incident? |
| --- | --- | --- |
| `Bot Run Completed` | `completed` | no |
| `Bot Run Partially Completed` (data warnings, no `[ERROR]`) | `partial` | no; L2 sees the data warnings from the BOT_LOG upload |
| `Bot Run Cancelled` (user pressed Cancel on the form) | `cancelled` | no; and not counted as a rerun |
| an `[ERROR]` / `[FATAL]` line, then the bot quiet and idle for 15 s (back at its task list) | failure (`ERROR_EXIT`) | yes |
| the bot window ends in the middle of a task | failure (`CRASH`, or `ERROR_EXIT` with an error line) | yes |
| stopped by GenieGuard after a hang | failure (`HANG`) – only that window is stopped | yes |

The bot then waits at its task list for the next task; GenieGuard keeps watching it.

It writes the final run report (`completed`, `partial`, `cancelled`, `failed` or `hung`).

If this run was a **rerun** (`parent_run_id`), GenieGuard also writes `incidents/outcome/<parent run>.json` with `success` or `failed`. Genie Pulse then resolves that incident, or marks the advice as not working. A cancelled rerun proves nothing, so no outcome is written.

### 3.4 When it failed

1. **Upload, log first** (FR-7): `incidents/incoming/<run_id>/log.txt`, then `meta.json` (bot, task, user, failure type, last step, whether the write step was reached, times with the PC's UTC offset). The `meta.json` arriving tells Genie Pulse that the upload is complete.
2. **Genie Pulse diagnoses it** within seconds:
   - it masks the log;
   - it tries, in order, outage checks, known-error rules, known issues, the knowledge base and only then the AI;
   - it writes the answer to `incidents/status/<run_id>.json`.
3. **GenieGuard shows the answer** (FR-9) in a window with the task's name. The buttons depend on the answer:
   - **Rerun**: the task is chosen inside the bot, so GenieGuard relaunches the **wrapper** with a note ("Run MF Task again: open IM and pick it"). The user's next run of that task, in any window of that bot, is linked as the rerun (FR-30);
   - **Raise ticket**, or **Add me to GIAT-xx** when another user already raised one for the same problem (FR-10, FR-21);
   - **Request access** instead, when the answer says the user has no access to the bot, task or drive (FR-32);
   - **Close**: GenieGuard writes `outcome = not_rerun`.
4. **The window keeps re-reading the answer** (FR-20, FR-21). When L2 moves the ticket to In Testing, the user sees "A fix is ready" with a Rerun button.

**Overnight (unattended) runs** show no window. When the answer says so, GenieGuard raises the ticket itself (FR-16).

---

## 4. Files in the S3 mailbox

| Key | Written by | Read by | Purpose |
| --- | --- | --- | --- |
| `incidents/watch/<run_id>.json` | GenieGuard | Genie Pulse | Run report, every run (FR-26). Rewritten, not appended |
| `incidents/sessions/<employee no.>.json` | GenieGuard | Genie Pulse | The bot windows open on the PC and what each is doing (FR-31) – Run monitor → Live → **Bots open** |
| `incidents/incoming/<run_id>/log.txt` | GenieGuard | Genie Pulse | The failed run's log so far |
| `incidents/incoming/<run_id>/meta.json` | GenieGuard | Genie Pulse | Run details; its arrival starts the diagnosis |
| `incidents/status/<run_id>.json` | Genie Pulse | GenieGuard | The answer for the user, updated as the ticket moves |
| `incidents/submitted/<run_id>.json` | GenieGuard | Genie Pulse | Raise ticket / Add me / Request access |
| `incidents/outcome/<run_id>.json` | GenieGuard | Genie Pulse | Rerun result for a failed run |
| `incidents/users/<employee no.>/open.json` | Genie Pulse | GenieGuard | The user's open failures, one per bot + task |
| `status/dependencies.json` | Genie Pulse | GenieGuard | Systems down, ETA, pilot mode, kill switch, long-run limits |
| `BOT_LOG/<bot>/<task>/<year>/<month>/<user>_Log_<date time>.txt` | the bot (today's flow) | Genie Pulse | Every finished run's log; used for data warnings and code findings |

---

## 5. How Genie Pulse handles several users, tasks and bots at once

| Situation | What happens |
| --- | --- |
| **One user, two bot windows at once** (different bots, or the same bot twice) | Each task run has its own run ID, run record and answer window. A hang stops only that window. Each task has its own entry in `open.json`. |
| **Several tasks one after another in one bot window** | One run per task, each with its own log file and run ID; the window itself is shown under **Bots open** (idle at its task list, or the task it is running). |
| **A rerun of one task** | Counted only against that task's open failure (`parent_run_id`). The user's other open tasks are untouched. On the Run monitor the running row shows "rerun of #12". The incident page lists **Runs of this problem**: the failure and every rerun. |
| **A rerun that fails again** | The first incident becomes "fix failed". The new failure is its own incident, linked by `parent_run_id`. The user's notice talks about the latest one only. |
| **No access to a bot or task** | The bot (or task) download is refused and logged as an error. The answer offers **Request access** only – one Jira access request per user + bot + task for the Genie team; never a known issue or a rerun. |
| **Several users, the same problem in one bot** | One incident per user's run, grouped into **one known issue** and one Jira ticket. Later users see "Ticket already raised – Add me". |
| **The same problem in different bots** | One known issue per bot (each bot has its own fix). The Correlation tab shows the link. |
| **A system down** (several users within 30 min) | One outage, one ticket. Every affected user gets the outage answer with the ETA. GenieGuard warns before the next start (FR-14). |
| **Older open failures of the same task** | When a later run of the same task works, older pending incidents are closed as "superseded", so they don't sit on the dashboard. |
| **Simulated runs** | Marked *simulated*. They never count as proof that an answer works, and are never counted with real runs for outage detection. |

The **Run monitor** shows all of this to L2:
- **Overview:** charts (runs per day, what ran when, how long each task takes, when bots run, where they fail).
- **Live**, **Bots & tasks**, **Users** and **History**.

Viewers see counts only and never user IDs. Users never see the Run monitor.

---

## 6. Files on the PC

All under `%LOCALAPPDATA%\GenieSim\`: the user's own profile. No admin rights are needed and nothing is installed.

| Path | What |
| --- | --- |
| `.simkey` | The 12-hour simulator key, encrypted for this Windows user (DPAPI). Deleted on Sign out. |
| `sim.json` | Genie Pulse address and tester options. |
| `scenarios.json` | What the next runs run into (Test controls). |
| `task_profiles.json` | How each task asks for input (form fields, dummy choices, file list, row count). Simulator only. |
| `runs.jsonl` | Runs on this PC, for Test controls. |
| `<employee no.>\Bots\<bot>\` | The bot's folder (`C:\GenieBot\<bot>` on a real PC): `bot.json` (the user's tasks for this bot), and one sub-folder per task with its input file and logs. |
| `<employee no.>\GenieGuard\requests\` | Start requests from the wrapper. |
| `<employee no.>\GenieGuard\alive.json`, `running.json` | Heartbeat and the open bot windows (for the wrapper). |
| `<employee no.>\GenieGuard\rerun.json`, `wrapper.json` | Rerun note for the wrapper; the wrapper's heartbeat (so GenieGuard relaunches it only when it is closed). |
| `<employee no.>\GenieGuard\guard.log` | GenieGuard's own log (no bot log content). Rotates at 512 KB. |

GenieGuard closes itself 1 minute after its last bot window is closed, or when the user signs out.

---

## 7. Interactive tasks (forms and file lists)

Some tasks ask the user for input before they start: a fund, a trade date, an account, an input file. The simulator has three task types, set per task in **Test controls → Users & tasks**:

| Type | The bot window shows | Log lines |
| --- | --- | --- |
| Batch | nothing; starts straight away | — |
| Form | drop-downs, a date and text fields with **Run** / **Cancel** | `Selected Fund : Sample Fund A` … |
| File | a list of input files with **Run** / **Cancel** | `Selected Input file : Sample_Input_01.csv` |

All values are **generic dummy data** (Sample Fund A, ACC-0001, XS0000000001 …) and stay on the PC. Overnight runs use the defaults without asking.

What GenieGuard and Genie Pulse do with them:

- **Form left open:** the run is `waiting`, never stopped, and the Run monitor shows **Waiting for the user**.
- **Cancel:** the run is `cancelled`. There is no incident, and it doesn't count as a rerun.
- **Nothing found for the selection:**
  - the error says `NoRecordsException: No records found for Fund=…`;
  - the built-in rule *Nothing was found for your selection* answers "check the fund, date, account or file you picked, then run again";
  - L2 sees the selections in the log.

---

## 8. Security on a company PC

- **Nothing to install:**
  - no admin rights, services, scheduled tasks or registry changes;
  - no listening ports;
  - files only under the user's own `%LOCALAPPDATA%`.
- **Least access:**
  - processes are opened with `PROCESS_QUERY_LIMITED_INFORMATION` only;
  - a hung bot is stopped with `taskkill /T /F`, for its own process tree only;
  - windows are only *read* (`IsHungAppWindow`), never clicked or changed.
- **Network:**
  - HTTPS only, with certificates checked against the Windows store;
  - plain HTTP only to `localhost` for a local test;
  - addresses with user names or passwords in them are refused.
- **Keys:** the simulator key expires after 12 hours and is encrypted with DPAPI. The real GenieGuard uses the bot's existing S3 access.
- **Personal data:** the log goes to the mailbox as is. Genie Pulse masks it before anything leaves the server or reaches the AI. GenieGuard never shows another user's data.
- **No code is downloaded or copied:** the bot runs from the simulator folder, as the real wrapper runs the downloaded task.

---

## 9. Troubleshooting

| Symptom | Look at |
| --- | --- |
| A task starts but nothing appears on the Run monitor | `guard.log` (report not sent?), the Genie Pulse address in `sim.json`, the key's expiry |
| A form task was stopped as hung | On Windows, check `guard.log` for "waits for the user". The window must still respond. On other systems, switch on *Bots write 'Waiting for user input'* in Test controls |
| No answer window after a failure | Genie Pulse intake running? `incidents/status/<run_id>.json` written? After 2 minutes GenieGuard says "No answer yet" |
| Two GenieGuards for one user | Not possible: the second one sees `alive.json` (younger than 6 s) and exits |
| GenieGuard stays open | It closes 1 minute after the last task ends; Sign out closes it at once |
