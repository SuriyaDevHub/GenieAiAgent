# Genie Pulse POC – end-to-end demo with the GenieGuard simulator

This runs the complete flow from a user's PC to L2 and back, with the Python GenieGuard simulator
(`tools/genieguard_sim`) standing in for the real GenieGuard. Allow about 30 minutes.

## Before the demo

1. **Use DEV or UAT** with a fresh database, so the numbers on Home start from zero.
   The simulator refuses PROD and the pilot.
2. **Admin → Pilot control → Live.** In shadow mode users see nothing, so the popup would stay empty.
   (`--ignore-shadow` shows it anyway, for a quick check.)
3. **Make sure Genie Pulse reads the mailbox.** Either:
   - the service runs with `GENIE_INTAKE_ENABLED=true` (the poller checks every few seconds), or
   - add `--poll-here` to every simulator command.
4. **Check write access.** The service bucket's keys must be able to write `incidents/` and `status/`.
   Run `sim.py run file-locked --auto` once: if it can't write, it says so straight away.
5. **For steps 5–6, Jira must be connected**, with a test project.
6. Open the console on **Home** next to the terminal.

Start the demo from the `backend` folder:

```powershell
.venv\Scripts\python ..\tools\genieguard_sim\sim.py demo
```

It pauses where you need to click in the console. Press Enter to go on.

## The story

| Step | What the simulator does | What the audience sees in Genie Pulse |
|---|---|---|
| 1 · Clean run | A normal run; nothing is uploaded | Nothing. GenieGuard only reports failures |
| 2 · File left open | Excel input file locked → upload → popup → user reruns, it works | Incident answered by a **rule** in seconds; after the rerun it's **Resolved**. Home: "Resolved by L1" +1 |
| 3 · Bad input data | Run finishes, one bond fails; `[WARNING] [DATA]` lines | Incident marked **Partly completed** with **Input data warnings** |
| 4 · Pricing API down | 4 users fail at once with HTTP 503 | **Systems & outages → Pricing API** opens. Users are told "not a bot problem". The next run is held back by the pre-flight check |
| ⏸ | | Close the outage in the console |
| 5 · Bot defect | The same NullReferenceException for 3 users in 2 tasks | **One known issue** with a "Why these runs are grouped" section. Confirm it and **Raise Jira**: one ticket, users per bot and task |
| ⏸ | | In Jira: fill in L2 RCA and L2 Resolution, move to **In Testing**. Click **Check Jira now** |
| Reruns | GenieGuard shows each of the 3 users "A fix is ready – please run the task again"; they rerun and all work | One email per user ("fixed – please rerun", preview only in DEV). Then the team email: **all reruns OK – move the ticket to Done** |
| ⏸ | | Move the ticket to Done (Genie Pulse never changes ticket statuses) |
| 6 · Regression | The same defect comes back | Flagged as a **regression**; the Genie team is emailed; L2 chooses Reopen or New linked ticket |
| 7 · Hang | No log line for 30 seconds | GenieGuard stops the bot; incident with failure type **HANG** |
| 8 · Code warning | `[WARNING]` in a catch block, run completes; written to `BOT_LOG/IM_SIM/` | **Log intake → Fetch logs → GenieGuard simulator → Scan → Process**. A **code finding** appears; no incident |
| 9 · Unknown error | An exception no rule knows | **AI** answer (if the AI platform is connected), shown to L2 as "AI suggestion – not checked yet" |
| 10 · Rerun fails | The user reruns and it fails again | Incident back in **My Work** as "Rerun failed" |
| 11 · Unattended | Overnight run, no one at the PC | No popup; a ticket request is created automatically |

End on **Home**: KPIs, the pipeline and "Recommended actions" now reflect the demo.

## Tips

- **After moving a ticket to In Testing by hand:** `sim.py fixes` plays what GenieGuard does at the next start – every
  affected user sees "A fix is ready" and reruns.
- **Replay one step:** `sim.py demo --only 4`, or `sim.py run outage`.
- **Faster:** `--speed 0` writes the logs instantly; `--hang 5` shortens the hang.
- **No popup available** (no tkinter, or a server session): add `--auto`.
- **Start again:** `sim.py cleanup` removes the simulator's S3 files. For empty numbers, use a fresh DEV database.
- **Every simulated incident has a "Simulated" badge**, so it can't be mistaken for a real one.
