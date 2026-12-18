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
   and a name. Tick the tasks this user runs: the list is **Bots & tasks** in Genie Pulse (tasks Genie Pulse has seen).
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
   - **My runs in Genie Pulse** lists the user's incidents with their state.

Logs are always written by the simulator from the chosen outcome – there is no way to paste a log.
The **system is down** list only offers systems whose error text Genie Pulse recognises, so the run really points at
that system; systems marked "needs 2+ users at once" open an outage only when two users fail within 30 minutes.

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

The management demo now runs in the browser: **Admin → Live demo** (see `docs/POC_DEMO.md`). It uses the same simulator
code (`backend/src/genie_ai/sim`); this command line stays for showing the Windows popup on a real PC.
