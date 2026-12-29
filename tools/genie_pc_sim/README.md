# Genie Bot PC simulator

The real chain, on one Windows PC, with real programs:

```
GenieBot.bat → wrapper (sign in, task menu, download) → GenieGuard (status strip + answer window) → bot (its own window)
                                                              │                                   │
                                                              └── incidents/ … via Genie Pulse ──┘ BOT_LOG/IM_SIM/ (end of run)
```

- **Nothing is picked on the user's screen.** The presenter arms a scenario in **Test controls** for a user and task
  (or everyone, or all tasks): input file in use, Pricing API 503 / no answer / unreachable, ICON not responding, bad
  rows, bot defect, unknown error, large file, frozen bot. It stays armed until you change it. The bot and GenieGuard
  show only what a real user would see. An API failure happens inside the bot – no fake server, no port.
- **The bot is a separate program** that works on its UI thread like the WinForms bots – during heavy work or a hang
  Windows really shows *Not Responding*. It writes its log line by line in the real format to its task folder and, at
  the end of the run, uploads it to the simulator's BOT_LOG folder (today's flow). A hung bot uploads nothing.
- **GenieGuard is `genieguard.py`** – Python standard library only, **no .NET needed**. It is its own program with a
  small always-on-top status strip and an always-on-top answer window, and it follows the same flow and files as the
  C# skeleton the Genie team will build from (`tools/genieguard-csharp`). It watches the real process (CPU of the bot
  and its child processes, e.g. Excel, read through Windows itself; log growth), uses the limits from Genie Pulse
  (real time: long run after 15 min, hang after 30 min idle), uploads failures, shows the answer, reruns, raises
  tickets / Add me, and re-reads the answer while its window is open (ticket number, fix ready).
- **No S3 keys on the PC.** GenieGuard and the bot send their files through Genie Pulse with a 12-hour simulator key
  (**Admin → Pilot control → PC simulator key**). The same `incidents/` mailbox as the workbench; only the contract's
  files, only test users 452xxxx, every run marked simulated. DEV and UAT only.

## One-time setup (Windows 11)

1. **Python 3.11+** from python.org (includes tkinter and the `py` launcher). Nothing else to install – no .NET,
   no pip packages.
2. In Genie Pulse (DEV or UAT):
   - **Admin → Pilot control → Live** (in shadow mode GenieGuard shows nothing to users).
   - Test users and their tasks: the workbench (`tools/genieguard_sim/workbench.py` → Users), 452xxxx only.
   - **Admin → Pilot control → PC simulator key → Create key**, copy it.

## Running

1. Double-click **TestControls.bat** – keep it open beside the Genie Bot windows (it is the presenter's panel).
2. Double-click **GenieBot.bat** – enter the Genie Pulse address, the key and the employee number, **Sign in**.
3. Pick a **bot** and press **Open bot** – as the real wrapper, it copies the bot's files to its folder
   (`%LOCALAPPDATA%\GenieSim\<employee no.>\Bots\<bot>\` here; `C:\GenieBot\<bot>` on a real PC) and starts it.
4. The bot window shows **its own task list**: pick a task and press **Run task**. When it ends the bot goes back to its
   list – run another task, or **Close** the bot. A bot can be opened twice to run a different task in each window.
5. Arm the next problem in Test controls, run the task again, and watch the bot, GenieGuard and the console.

**One window per failure.** When a task fails, GenieGuard opens one window straight away ("Checking what
happened…"); the answer appears in that same window, and after **Raise ticket** or **Request access** it stays open
and shows the ticket number when it arrives. The answer text can be selected and copied (**Copy text**, Ctrl+C, or
right-click → Copy) – e.g. to paste the steps into an email or chat.

**Rerun.** The task is chosen inside the bot, so **Rerun** in GenieGuard's answer window relaunches the Genie Bot
window with a note ("Run MF Task again: open IM and pick it"). The user's next run of that task, in any window of that
bot, counts as the rerun.

**Several bots at once.** One GenieGuard per signed-in user watches every bot window they open – of different bots or
two windows of the same bot. It finds each task run from the new log file the bot writes (the bot and task names are in
its first lines), so it works for any bot with no setup. A frozen task stops only its own window. The Genie Bot window
lists **Open bots** and what each is doing; the console shows them under **Run monitor → Live → Bots open**.

**Several users on one PC:** open GenieBot.bat again and sign in as another 452xxxx user – each has its own folder and
its own GenieGuard. **Start with GenieGuard** off shows today's behaviour: only the bot, its log uploaded at the end,
and nothing at all when it hangs.

**The Run monitor.** GenieGuard reports every run to Genie Pulse – at its start, every few minutes and at its end – so
**Run monitor** in the console shows every run live, per bot and task, per user, and the history. In the "two tasks"
story, open **Run monitor → Live**: both runs appear at once; the large one becomes a long run, the frozen one is stopped.
The bot window of a large file stays responsive and shows "Processing record n of N"; only a frozen bot shows
*Not Responding*. GenieGuard closes itself a minute after its last task ends.

**Test controls** – left: who and which task; middle: what their next runs run into (each card says what the bot does
and what Genie Pulse should do); right: **Arm**, what is armed now, **Everything clean**, and **Stories**:

| Story | Arms | Next-step button |
|---|---|---|
| System down for several users | Pricing API 503 for everyone | **System back** – users rerun, incidents resolve |
| Bot defect: raise, Add me, fix ready | Defect for the chosen task | **Fix released** – after moving the Jira ticket to In Testing |
| User can fix it (file in use) | File in use for the chosen user and task | **User closed the file** – then Rerun |
| Form task: waiting, wrong selection, cancel | Wrong selection for the chosen form task | **Everything clean** – then leave the form open, and press Cancel once |
| Two bot windows: busy vs stuck | Large file in one window, frozen task in the other (one user, same bot opened twice) | **Everything clean** |

**Tasks that ask for input.** Some tasks show a form (drop-downs, a date, text fields) or a list of input files
before they start, with **Run** and **Cancel**. All values are generic dummy data (Sample Fund A, ACC-0001,
XS0000000001 …). A form left open is *waiting for the user*: GenieGuard never stops it, and the Run monitor shows
**Waiting for the user**. **Cancel** ends the run as *cancelled* – no incident. The **Wrong selection** card makes
the bot find no records for what was picked; Genie Pulse answers "Nothing was found for your selection".

**Test controls → Users & tasks** (DEV/UAT testers, needs the saved key):
- **Users:** add or remove 452xxxx test users.
- **Tasks:** the catalog of bots and tasks Genie Pulse knows. **Refresh from S3** reads the BOT_LOG folders again.
  Tick tasks and **Save this user's tasks** to change a user's task menu; the Genie Bot window's **Refresh tasks**
  picks it up.
- **Access:** click a task, then tick *No access to this task* or *No access to the whole bot* and Save. The user
  still sees it in their menu. Opening a bot without access: the **wrapper's** bot download is refused – no bot window
  opens; the wrapper writes its own log in `GenieWrapper_<ENV>\<bot>_<date time>.txt` (like `C:\GenieWrapper_UAT\`
  on a real PC) and uploads it to the simulator's `Wrapper_logs_SIM/<bot>/<year>/<month>/`. GenieGuard watches that
  folder (FR-33). With GenieGuard off, Fetch logs → *Simulator wrapper logs* picks the failure up from S3. Running
  a task without access: the task is refused inside the bot. Either way GenieGuard shows
  **Request access**; Genie Pulse raises one Jira access request per user + bot + task (Tickets & Follow-up →
  Access requests), and Done in Jira emails *Access granted*.
- **How the task asks for input:** batch, form or file; the form fields (`Name | choice | A, B` or `Name | text`),
  the file list and the number of rows. **Back to default** restores the guess from the task's name.
- *Bots write "Waiting for user input"* (optional, FR-28): for checks on PCs where the window check isn't available.

How GenieGuard works with the bot, S3 and Genie Pulse is explained in `docs/GENIEGUARD_PYTHON.md`.

The list at the bottom shows the runs on this PC as they happen: result, the answer GenieGuard showed, and whether the
run counted as the rerun of an open failure.

Times are real. For a shorter demo, lower the limits for the task in **Run monitor → Long runs → Limits** (for
example long run after 2 min, hang after 3 min) – GenieGuard reads them before each start.

**Clean up:** **Admin → Pilot control → Delete the simulator's files** deletes what the PC simulator wrote to S3;
delete `%LOCALAPPDATA%\GenieSim\<employee no.>` for the local files. **Sign out** in the Genie Bot window deletes the saved key.

## Safe for a locked-down company PC

The simulator is built to raise no security flags on a managed Windows 11 PC:

- **No admin rights, no install.** It needs only Python from python.org (or the Microsoft Store) – no pip packages, no
  .NET, no services, no scheduled tasks, no registry changes, no start-up entries.
- **Stays in your profile.** Everything it writes is under `%LOCALAPPDATA%\GenieSim` (nothing at `C:\`).
- **No code is downloaded or copied.** "Downloading a task" writes only the task's settings and input file; the bot
  program always runs from the simulator's own folder.
- **No listening ports, no fake servers.** It only makes outgoing HTTPS calls to your Genie Pulse address (plain http is
  refused unless Genie Pulse runs on the same PC). Certificates are always checked, using the Windows certificate store.
- **The key is protected.** The 12-hour simulator key is stored encrypted for your Windows account only (DPAPI) and
  deleted on **Sign out**. It works only in DEV and UAT, only for test users 452xxxx, and only on the simulator's
  `incidents/` mailbox and its own BOT_LOG folder (never the real bots' logs).
- **Least access to processes.** GenieGuard reads the CPU time of the bot it started (and that bot's child processes)
  with the lowest Windows access right (`PROCESS_QUERY_LIMITED_INFORMATION`), and stops only that bot's own process tree.
- **Its own log.** `%LOCALAPPDATA%\GenieSim\<employee no.>\GenieGuard\guard.log` (no key, no personal data beyond the
  test employee number) – useful if your security team asks what it did.
