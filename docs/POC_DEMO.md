# Genie Pulse POC – demo script (GenieGuard workbench)

A real-time, end-to-end demo: test users run bot tasks on "PCs" in the **GenieGuard workbench**, and the audience
watches Genie Pulse answer them, group them, raise one Jira ticket and tell the users. Everything is real – the S3
mailbox, Genie Pulse, Jira (gojira) and the e-mail previews. Only the PCs are simulated.

> The console's Live demo page was removed in Dec 2026. The workbench (`tools/genieguard_sim/workbench.py`) does
> everything it did, for any user and any task, and is what the Genie team will compare the real GenieGuard against.

**Screen layout (projector):** left half the workbench with two or three PC windows; right half the Genie Pulse
console (Incidents, Known issues, Systems & outages, Notifications).

## Before the demo (10 min)

1. DEV or UAT only. `git pull`, `npm run build` in `frontend`, restart the backend.
2. **Admin → Pilot control → Live** (in shadow mode the PCs show nothing). Jira on, create mode **auto**.
3. Start the workbench:
   ```powershell
   cd backend
   .venv\Scripts\python ..\tools\genieguard_sim\workbench.py
   ```
4. Click **Clear simulated test data** (bottom right) to start from a clean slate. It closes what earlier simulated runs
   left open and deletes the simulator's S3 files – real incidents are never touched, nothing is deleted from the
   database.
5. Make sure three test users exist (employee numbers **452xxxx** only), e.g. 4520001 Asha, 4520002 Ben,
   4520003 Chen, all with the same two tasks of one bot. **Open PC** for each.

## Act 1 · "I can fix it myself" – 3 min

| Click | What the audience sees | Say |
|---|---|---|
| Asha: task 1, **Input file left open in Excel**, **Run** | Log lines stream; in seconds the window says *Close the Excel files used by this task · Rerun the task* | "A rule answered in seconds – no ticket, no wait, in plain words." |
| Asha: **Rerun – it works** | The incident closes as resolved in the console | "Genie Pulse learns this answer worked." |

## Act 2 · "It's not the bot" – 5 min

| Click | What the audience sees | Say |
|---|---|---|
| Ben and Chen: **A system is down → Pricing API**, **Run** within a few minutes | Both windows: *Pricing API is not available – not a bot problem. Nothing to do… Don't run this task again until the system is back.* Console: one outage on **Systems & outages**, one team e-mail | "Two users, one alert – Prod Support didn't get two calls." |
| Ben: **Raise ticket…** anyway | Window: *No ticket needed – Genie support already knows Pricing API is down.* No Jira ticket is created | "Users can't flood Jira during an outage." |
| Console: **Update message / ETA → 15:30 → Save – tell affected users** | Within 30 s both windows show *Expected back: 15:30*; each user gets one *Update* e-mail (Notifications) | "The ETA reaches people who already failed – not only the next run." |
| Chen: run the task again | Pre-flight: *Pricing API is down – expected back 15:30* (**Wait** / **Run anyway**) | "GenieGuard checks before it starts." |
| Console: **Mark recovered** | Windows: *Pricing API is back – run the task again*; "back" e-mails | |

## Act 3 · "One problem, one ticket" – 10 min

| Click | What the audience sees | Say |
|---|---|---|
| Asha: task 1, **Bot defect**, **Run** | *Click Raise ticket so Genie support fixes the bot and emails you when it is done · Don't run this task again…* | "Honest: nobody is told until there is a ticket." |
| Asha: **Raise ticket…** | Ben's and Chen's windows will say *A ticket is being raised…*, then Asha's: *Ticket raised – GIAT-xx* | |
| Ben: task 2, **Bot defect**, **Run** | *Ticket already raised – GIAT-xx* with **Add me to GIAT-xx** | "Same root cause, other task – grouped automatically into one known issue." |
| Ben: **Add me** | gojira: Ben's employee number appears in **Users Affected** straight away; one team e-mail | |
| gojira: L2 fills **L2 RCA / L2 Resolution**, moves the ticket to **In Testing**; console: **Check Jira now** | Asha's and Ben's windows: *A fix is ready – run the task again*; one e-mail each | |
| Asha and Ben: **Rerun – it works** | Known issue: *All reruns passed – move to Done*; team e-mail with the rerun numbers | "L2 closes it – Genie Pulse never changes a ticket's status." |

## Act 4 · Safety nets – 5 min (pick two)

- **Bot hangs** (30 s): GenieGuard stops the bot and reports a hang – the window never stays frozen.
- **Overnight run** ticked + **Bot defect**: the ticket is raised automatically; the window says *Nothing to do – a
  ticket has been raised*.
- **Same error as my open ticket**: *you are already on GIAT-xx* – no second ticket, no Add me.
- **Close bot & GenieGuard**, then run any task: GenieGuard checks every open failure first (FR-23).
- **No access**: in Test controls → Users & tasks, click a task and tick *No access to this task* (or *No access to
  the whole bot*), Save. Without bot access the **wrapper's** download fails ("Download failed", no bot window); the
  wrapper writes its own log (`GenieWrapper_<ENV>\IM_<date time>.txt`) and uploads it to `Wrapper_logs_SIM/IM/…`.
  Without task access the bot opens but the task is refused. Either way GenieGuard shows **Request access**.
  Click it → *Access requested – GACC-n*; run it again → *Access already requested*. Move the Jira request to Done →
  the user's email preview says *Access granted*. L2 sees it under Tickets & Follow-up → Access requests.
- **Regression**: run the defect again after the ticket is Done → the team is alerted once; users are not asked to
  raise a ticket.

## Showing it on a real PC (Genie Bot PC simulator)

For an audience that should see the real thing – a bot window that freezes, GenieGuard popping up on top – use the
PC simulator (`tools/genie_pc_sim/README.md`) on your PC instead of the workbench. Nothing is chosen from a list: you
set up the cause in **Test controls** before the user starts the task, so the audience discovers it with them.

As on a real PC, the Genie Bot window lists the user's **bots**; **Open bot** opens the bot, which shows its own task
list – the user runs a task there, then maybe another. **Rerun** in GenieGuard brings the Genie Bot window back: open
the bot and pick the task again. Use the **Stories** in Test controls – each arms the scenario and shows the next button
to click.

1. **"I can fix it myself"** – story *User can fix it*. Open the bot and run the task: GenieGuard says close the
   file and rerun. Click **User closed the file**, then **Rerun** in GenieGuard, open the bot and pick the task again –
   resolved in the console.
2. **"It's not the bot"** – story *System down for several users*. Run a task as two users (two Genie Bot
   windows): one outage, one ticket. Click **System back**; both users rerun.
3. **"One problem, one ticket"** – story *Bot defect*. User 1 raises a ticket; user 2 sees "Ticket already raised –
   Add me". Move the Jira ticket to In Testing: "A fix is ready" appears in the open GenieGuard window. Click
   **Fix released**; users run the task again.
4. **"Busy or stuck?"** – story *Two bot windows* for one user. Open the bot twice and run one task in each:
   GenieGuard's strip shows both windows and **Run monitor → Live → Bots open** lists them; the large one is a long run (Run monitor → Long runs), only the frozen one is stopped. (Lower the task limits first if
   you can't wait 15 / 30 minutes.)
5. **"A form waits for the user"** – story *Form task*. Start a form task (e.g. MF Task) and leave the form open
   past the hang limit: the Run monitor shows **Waiting for the user** and nothing is stopped. Fill it in and press
   **Run**: the bot finds no records ("Nothing was found for your selection" – check the fund or date). Start it
   again and press **Cancel**: the run ends as *cancelled*, with no incident.
6. **"How did the bots do this week?"** – open **Run monitor → Overview**: runs per day, what ran when (one lane per
   user for L2), how long each task takes, when bots run, and where they fail. Click a bar to open those runs.
7. **"Today vs tomorrow"** – arm *Frozen bot*, start once **without** GenieGuard (nothing reaches anyone) and once
   with it (stopped after the hang limit, uploaded, answered).

## Start again

**Clear simulated test data** in the workbench. Simulated runs never count toward a real outage or as proof that an
answer works, before or after clearing.

## Tips

- The workbench's **Test checklist** tab has the same scenarios with Pass / Fail boxes for a UAT sign-off.
- **Timeline – every PC** in the main window is the best thing to leave on the projector between acts.
- If a window says nothing in Act 3, check **Admin → Pilot control** (Live), Jira create mode (auto) and
  **Admin → Integrations → Jira**.
