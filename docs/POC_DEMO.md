# Genie Pulse POC – live end-to-end demo

The demo runs in the console: **Admin → Live demo** (managers, DEV or UAT only). Three users' PCs are played in
real time against this Genie Pulse:

- each PC writes a bot log, and its GenieGuard uploads the failure to the S3 mailbox (`incidents/incoming/…`);
- Genie Pulse's poller picks it up, diagnoses it and writes the answer back (`incidents/status/…`);
- the PC window shows that answer, the user's choice (Rerun / Raise ticket / Close) goes back through S3;
- Jira and e-mail are the real ones. **You move the Jira ticket in gojira yourself** – Genie Pulse never changes a
  ticket's status.

Nothing is faked on the Genie Pulse side: the incidents, known issues, outages, tickets and e-mails are created by the
normal code. Every simulated incident carries a **Simulated** badge and never counts as proof that an answer works.

| User | Employee no. (fake) | Task |
|---|---|---|
| Asha | 90000101 | DMDS Bond Set-up |
| Ben | 90000102 | DMDS Bond Set-up |
| Chen | 90000103 | Warrants Recon |

Allow 25–30 minutes for all four acts.

## Before the demo

1. **DEV or UAT.** The page refuses PROD and the pilot.
2. **Admin → Pilot control → Live.** In shadow mode the PCs get no answer (the page warns you).
3. **The service bucket keys can write `incidents/` and `status/`.** Play Act 1 once beforehand: if it can't write,
   Asha's window shows the error.
4. **Jira connected** with the test project (needed for Act 3 and the regression in Act 4).
5. **Reading the mailbox:** if the background poller is off (`GENIE_INTAKE_ENABLED=false`), the page hands each upload
   over by itself – the status bar says "Poller off – the demo hands files over". Nothing to set.
6. Click **Reset demo** to start from a clean session (see *Start again*).

Put the browser full screen. The page has three columns: the act card on top, the three PC windows, and on the right
**What Genie Pulse did** (live checks, each linked to the console page) and **Follow a user**.

## The four acts

### Act 1 · I can fix it myself (Asha) – 3 min

**Click** *Start – Asha*. Her window shows the log lines, then "Checking the problem…", then the answer.

**Say:** "No IT ticket: Asha gets a plain answer on her own PC within seconds – close the file in Excel and run it
again."

**Click** *Rerun*. The clean run goes back through S3 and the incident resolves itself.

**Point at:** the checklist (answered by a rule, rerun worked, incident resolved) and **Follow a user → Asha**:
upload → incident → answer → rerun → resolved, with her employee number all the way through.

### Act 2 · It's not the bot (all three) – 5 min

**Click** *Start – Asha, Ben, Chen*. The three users fail with HTTP 503 from the Pricing API, a few seconds apart.

**Say:** "Three failures, one cause. Genie Pulse opens one outage instead of three bot tickets, and tells the users
it's not a bot problem."

**Click** *Start the task* on Asha's window: GenieGuard checks the systems first and holds the run back ("Pricing API
is down – wait or run anyway").

**Then** open the outage from the checklist link and click **Mark recovered**. Within a few seconds
each window changes to **"Pricing API is back"** with a Rerun button.

### Act 3 · One problem, one ticket (all three) – 10 min

The outage from Act 2 must be closed first, or GenieGuard holds these runs back.

**Click** *Start – Asha, Ben, Chen*. The same bot defect hits all three users in two tasks.

**Say:** "Genie Pulse groups the three failures into one known issue. The users are told there's nothing for them to
do – support already knows."

1. **Click** the checklist link *Grouped into one known issue* → **Confirm and raise ticket**. One ticket, with the
   users counted per bot and task (no names or IDs in Jira).
2. **In gojira:** fill in *L2 RCA* and *L2 Resolution* and move the ticket to **In Testing**.
3. Back on the Live demo, **click** *Check Jira now* in the checklist (otherwise it's picked up at the next Jira check).
4. Each window changes to **"A fix is ready – please run the task again"**. The users' e-mails appear under
   *E-mails* (preview only in DEV).
5. **Click** *Rerun* on each window. When all three pass, the team gets the e-mail **"All reruns OK – move the ticket
   to Done"** with the rerun numbers.
6. **In gojira:** move the ticket to **Done**, then *Check Jira now*.

**Say:** "One ticket for three users, tested by the people who had the problem. Genie Pulse asks the team to close
it – it never moves the ticket itself."

### Act 4 · Safety nets – 5 min

**Click** *Start – Ben, Asha, Chen*. Three things happen at once:

- **Ben – hang:** his bot writes nothing for 30 seconds (countdown in the window). GenieGuard stops it and it's
  reported as **HANG**.
- **Asha – unattended:** an overnight run, nobody at the PC. No window; a ticket request is created automatically.
- **Chen – regression:** the defect from Act 3 comes back. It's flagged as a **regression** and the Genie team is
  e-mailed. L2 decides on the known issue: *Reopen* (comment only) or *New linked ticket*.

### Extras (optional)

- **Asha – bad input data:** the run finishes, one bond fails with `[WARNING] [DATA]` lines – marked **Partly
  completed** with input data warnings.
- **Ben – unknown error:** no rule knows it; the **AI** suggests an answer (if the AI platform is connected), labelled
  "AI suggestion – not checked yet" for L2.

End on the **Command Centre**: KPIs, pipeline and Recommended actions now reflect the demo.

## Start again

**Reset demo** (top of the page, waits until every PC is idle):

- closes the open simulated incidents, dismisses known issues made only of simulated runs, and closes outages
  caused only by simulated runs;
- deletes the simulator's S3 files and starts a new session, so the checklist starts from zero;
- never touches real incidents, known issues or outages, and deletes nothing from the database (it's audited);
- Jira tickets raised during the demo stay in gojira – close them there.

Runs closed by a reset never count as history, and simulated runs are never counted together with real runs when
Genie Pulse looks for an outage – a demo can't make a real user's failure look like an outage.

## Tips

- **A step looks stuck:** check the status bar – Pilot must be *Live*; Jira and Mail show their connection state.
- **Answers come slowly:** with the background poller on, Genie Pulse checks the mailbox every few seconds; that's
  the real speed.
- **Showing GenieGuard on a real PC:** the command-line simulator with the Windows popup is still there –
  `.venv\Scripts\python ..\tools\genieguard_sim\sim.py run file-locked` (see `tools/genieguard_sim/README.md`).
- **Free testing as any user:** the **GenieGuard workbench** (Windows app) runs any test user (452xxxx) on any task
  from Bots & tasks with the outcome you choose – `.venv\Scripts\python ..\tools\genieguard_sim\workbench.py`
- **Two users, one ticket (workbench):** set **Admin → Pilot control → Live** with *Create Jira tickets automatically*
  on. Open two PCs and run **Bot defect** on both – different tasks of the same bot are fine. Both windows now say
  "Other users have hit this problem too" (known issue KI-n, grouped automatically). User A clicks **Raise ticket…** →
  B's window says "A ticket is being raised for this problem"; within ~15 s A sees "Ticket raised – GIAT-xx" and B's
  window changes by itself to "Ticket already raised – GIAT-xx" with **Add me to GIAT-xx**. If no number appears, the
  window says why (Jira off, shadow mode, manual create mode, Jira error). B clicks it → open the ticket in gojira: Users Affected now lists both
  employee numbers. A and B click **Close bot & GenieGuard**; L2 moves the ticket to In Testing; the Mailbox tab shows
  the "fixed" e-mail; **Start GenieGuard** → "A fix is ready" → **Rerun – it works**. The main window's timeline tells
  the whole story.
  (see `tools/genieguard_sim/README.md`).
