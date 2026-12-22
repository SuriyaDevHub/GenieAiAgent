# GenieGuard simulator (POC only)

A small Python stand-in for **GenieGuard**, the desktop companion the Genie team will build in C#
(`docs/GENIEGUARD_REQUIREMENTS.md`). It lets you show the whole Genie Pulse flow before the real GenieGuard exists:

1. It "runs" a Genie Bot task: writes a realistic bot log line by line into a local task folder.
2. When the run fails, it uploads the log and `meta.json` to the service bucket (`incidents/incoming/<run>/`),
   exactly as GenieGuard will.
3. It waits for Genie Pulse's answer (`incidents/status/<run>.json`) and shows it in a **Windows popup**:
   what happened, what to do, Rerun / Raise ticket / Email support / Close.
4. It writes the user's choice back: `incidents/submitted/<run>.json` (ticket) and
   `incidents/outcome/<run>.json` (rerun worked / failed / not rerun).

It can also write bot logs straight into **`BOT_LOG/IM_SIM/`** (`--mode botlog`), the way the bot uploads logs today.
Those are read on **Log intake → Fetch logs → GenieGuard simulator**, never by a scan of the real logs.

**Safety**

- Runs only when `GENIE_ENV` is `dev` or `uat`. It refuses PROD and the pilot.
- Uses fake employee numbers (`9000000x`; the workbench only takes `452xxxx`) and fake ISINs only.
- Every incident it creates is marked **Simulated** in the console.
- It uses the service's own settings, passkeys and storage code. Nothing in `connectors/`, `config.py` or `.env` changes.

## Workbench: play any test user (Windows app)

`workbench.py` is a separate window for free testing: you pick **who** runs, **which task** and **what happens**.

```powershell
cd backend
.venv\Scripts\python ..\tools\genieguard_sim\workbench.py
```

1. **Test users.** Click **Add user…** and enter an employee number **452xxxx** (7 digits; other numbers are refused)
   and a name. Tick the tasks this user runs: the list is **Bots & tasks** in Genie Pulse plus every task folder in
   the log bucket – click **Refresh tasks from S3** in the main window to list `BOT_LOG/<bot>/<task>/` for all bots
   (folder names only, no log is read; the simulator's `_SIM` folders and tasks switched off in Bots & tasks are left
   out).
   The users are saved next to the simulator's state (`<data dir>/genieguard_sim/users.json`), not in the repository.
2. **Open PC.** One window per user – open several side by side. Like the wrapper, the user picks one of their tasks.
3. **What happens:** runs cleanly · input file left open in Excel · bad input data (partly completed) · a system is
   down (pick the system) · bot defect (the same error for everyone) · bot hangs (pick the seconds) · an error no rule
   knows · my own error (type the exception and message). Tick **Overnight run** for an unattended run.
4. **Run.** The log is written line by line, GenieGuard uploads the failure, and Genie Pulse's answer appears in the
   window with **Rerun – it works**, **Rerun – fails again**, **Raise ticket…** and **Close**.
   - A system that is down holds the next run back (**Wait** / **Run anyway**).
   - Every 30 seconds the window re-reads the answer of the open failed run: **"A fix is ready"** (known issue In
     Testing or Done) and **"<system> is back"** show up by themselves. **Check for fixes now** does it at once.
   - **My runs in Genie Pulse** lists the user's incidents with their state; **Mailbox** lists the e-mails Genie Pulse
     made for this user (in DEV they are previews only) – click one to read it.
   - Each answer ends with **Genie Pulse decided: …** (rule, known issue, knowledge base or AI; ticket; outage).
5. **Ticket already raised.** Runs of different users with the same problem are grouped into one known issue at
   once (also across tasks, and across bots when the error is in shared Genie code). While a ticket is being
   created the other windows say **"A ticket is being raised for this problem"**, and the window re-checks every
   5 seconds; if no number comes, it says why (Jira off, shadow mode, manual create mode, Jira error).
   Then every other user with the same problem sees
   **"Ticket already raised – GIAT-xx"** in their open window by itself, with **Add me to GIAT-xx** instead of Raise
   ticket. Clicking it adds that user's employee number to the ticket's **Users Affected** straight away. A user who
   runs into the problem later is told at once.
6. **Close bot & GenieGuard.** After raising a ticket the user closes everything: nothing is checked while it is
   closed, and the open failures are kept (also when you restart the app). **Running any task starts GenieGuard
   again**, as the wrapper does: it first checks every open failure (**A fix is ready**, **<system> is back**, or still
   being worked on), then runs the task. **Start GenieGuard** does the same without running a task.
7. **Checks are per task, and nothing is blocked.** Each task keeps its own open failure; the task list marks them
   ("· open GIAT-xx"). Running another task is not affected. Running a task that has an open ticket shows a
   pre-flight notice only (**Run anyway** / **Check for update**).
   - **Same error as my open ticket** (What happens) fails the task again with the same error: the answer says the
     ticket is already raised and **you are already on it** – no Raise ticket or Add me.
   - **Runs cleanly** on a task with an open failure is its rerun. While the ticket is open and no fix was released,
     the user is **recovered**: their incident closes as "Worked on rerun – no fix released", Jira Users Affected marks
     them "(recovered)" and the ticket stays open. When every affected user has recovered and nothing failed for
     2 business days, L2 gets "Looks intermittent" (Close as intermittent / Keep open). After 3 recoveries the known
     issue suggests "Run the task once more" as the users' workaround for L2 to approve.
   - **My open issues** lists one line per task with **Check for update**, **Show**, **Rerun – it works** and
     **Rerun – fails again**.
8. **Test checklist** (tab) lists nine end-to-end scenarios with how to test each and what should happen; mark
   them Pass or Fail (saved in `<data dir>/genieguard_sim/checklist.json`). The same scenarios are automated in
   `backend/tests/test_workbench.py`.
9. **Pending failures come from Genie Pulse too.** Before a task starts, the workbench also reads the user's
   `incidents/users/<employee no.>/open.json` (FR-23). If the PC forgot a failure (window closed, PC replaced) the
   pre-flight still says "Your last run … failed. This run will count as your rerun", and the run reports on it.
10. **Timeline – every PC** in the main window shows what happened on all PCs in order – handy on a projector.
11. **Clear simulated test data** (bottom right) starts again: simulated incidents still open are closed, known issues
    and outages made only of simulated runs are closed, and the simulator's S3 files are deleted. Real incidents are
    never touched and nothing is deleted from the database. (This replaces the Reset of the removed Live demo page.)
12. **During an outage** a Raise ticket click creates no Jira ticket – the window says "No ticket needed – Genie support
    already knows <system> is down". When L2 changes the ETA on **Systems & outages**, open windows show it within
    30 seconds.

The demo script for management is `docs/POC_DEMO.md`.

Logs are always written by the simulator from the chosen outcome – there is no way to paste a log.
The **system is down** list only offers systems whose error text Genie Pulse recognises, so the run really points at
that system; systems marked "needs 2+ users at once" open an outage only when two users fail within 30 minutes.

### Scenario packs

**Scenario packs…** (main window) plays short stories by itself on the pack's own test users (4529001–4529006)
and real tasks from your list – two bots are needed, one of them with two tasks. Each step is checked and logged.
Where a person must act (move a Jira ticket, look at a console page) the pack waits: do it, then click **Continue**;
**Open in console** opens the page to look at.

| Pack | What it shows |
|---|---|
| Same bot, two tasks – one ticket | A raises a ticket; B (another task) gets "Ticket already raised" and clicks Add me; the Jira summary names the bot only and both tasks are listed |
| Same error in two bots – Correlation | Each bot gets its own known issue; Incidents → Correlation suggests the link for L2 |
| Silent outage – several bots, one system | Three users of two bots get the same 503; Correlation → Same time, same system |
| Partly completed run with data warnings | No e-mail to the user; Findings → Data warnings has the evidence |
| Unattended overnight run | No window; a ticket is raised automatically |
| Fix in testing | User closes GenieGuard; L2 moves the ticket to In Testing (manual); GenieGuard starts again and says the fix is ready; rerun works |

**Play all** runs them in order. Clear simulated test data afterwards.

## What you need

- The Genie Pulse backend on the same machine (DEV or UAT), with its `.venv`.
- Python with **tkinter** for the popup. It comes with the python.org Windows installer. Without it, add `--auto`.
- Write access, with the service bucket's keys, to `incidents/` and `status/`. Also `BOT_LOG/IM_SIM/` in the log
  bucket if you use `--mode botlog`.

## Commands

Run from the `backend` folder, with the backend's Python:

```powershell
cd backend
.venv\Scripts\python ..\tools\genieguard_sim\sim.py list
.venv\Scripts\python ..\tools\genieguard_sim\sim.py run file-locked
.venv\Scripts\python ..\tools\genieguard_sim\sim.py run 5 --auto
.venv\Scripts\python ..\tools\genieguard_sim\sim.py rerun --user 90000005 --result ok
.venv\Scripts\python ..\tools\genieguard_sim\sim.py demo
.venv\Scripts\python ..\tools\genieguard_sim\sim.py cleanup
```

| Command | What it does |
|---|---|
| `list` | The 11 scenarios, with the users and tasks each one uses |
| `run <id or name>` | Plays one scenario for each of its users. The first user gets the popup; the others take the default action |
| `rerun --user U [--task T] [--result ok\|fail]` | Reruns that user's last failed run |
| `fixes [--user U] [--result ok\|fail]` | What GenieGuard does when the wrapper starts: for runs whose ticket is now In Testing or Done, it shows "A fix is ready – please run the task again" and reruns |
| `demo` | The full POC story, pausing where you click in the console. `--only 2,4,5` plays only those steps |
| `cleanup` | Deletes the files the simulator wrote to S3 (incidents remain in the database) |

| Option | Meaning |
|---|---|
| `--auto` | No popup; the scenario's default action is taken |
| `--action rerun-ok\|rerun-fail\|ticket\|close` | With `--auto`: override the default action |
| `--rerun ok\|fail` | Whether the rerun works |
| `--mode guard\|botlog` | `guard` = through the GenieGuard mailbox (default); `botlog` = write to `BOT_LOG/IM_SIM/` |
| `--poll-here` | Process the files from the simulator itself. Use it when the service runs with `GENIE_INTAKE_ENABLED=false` |
| `--hang 30` | Seconds of silence before a hang is reported (default 30) |
| `--speed 0.25` | Seconds between log lines; `0` for instant |
| `--no-preflight` | Start the task even if `status/dependencies.json` says its system is down |
| `--ignore-shadow` | Show the popup even in shadow mode (normally the user sees nothing in shadow mode) |

## Scenarios

| # | Name | Shows |
|---|---|---|
| 1 | clean | Nothing goes wrong; GenieGuard uploads nothing |
| 2 | file-locked | Rule answer in seconds; the user closes Excel and reruns |
| 3 | partial-data | Run finishes, one item fails; `[WARNING] [DATA]` lines explain why |
| 4 | outage | Pricing API down for 4 users → one outage, "not a bot problem"; the next run is stopped by the pre-flight check |
| 5 | bot-defect | 3 users in 2 tasks → one known issue, one Jira ticket |
| 6 | regression | The same defect after the ticket was Done → the team is alerted |
| 7 | hang | No log line for 30 s → GenieGuard stops the bot and reports a hang |
| 8 | code-warning | `[WARNING]` in a catch block, run completes → a code finding (use `--mode botlog`) |
| 9 | unknown | No rule knows it → AI suggestion, L2 reviews |
| 10 | rerun-fails | The rerun fails again → back to L2 |
| 11 | unattended | No window; a ticket is requested automatically |

The management demo uses the workbench (see `docs/POC_DEMO.md`). This command line stays for showing the Windows popup
on a real PC; to close what its runs left open in Genie Pulse, use **Clear simulated test data** in the workbench.
