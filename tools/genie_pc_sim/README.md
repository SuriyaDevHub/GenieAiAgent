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
3. Pick a task, **Start task**. The first start downloads the task into `C:\GenieSim\<employee no.>\Tasks\<bot>\<task>\`.
4. Arm the next problem in Test controls, start the task again, and watch the bot, GenieGuard and the console.

**Several tasks at once.** One GenieGuard per signed-in user watches every task they start from the Genie Bot
window: start a second task while the first runs and both appear in GenieGuard's strip, each watched on its own. A
frozen task is stopped without touching the other. Starting a task that is already running is refused (the button
shows *Already running*). The Genie Bot window lists **Running now**.

**Several users on one PC:** open GenieBot.bat again and sign in as another 452xxxx user – each has its own folder and
its own GenieGuard. **Start with GenieGuard** off shows today's behaviour: only the bot, its log uploaded at the end,
and nothing at all when it hangs.

**Test controls** – left: who and which task; middle: what their next runs run into (each card says what the bot does
and what Genie Pulse should do); right: **Arm**, what is armed now, **Everything clean**, and **Stories**:

| Story | Arms | Next-step button |
|---|---|---|
| System down for several users | Pricing API 503 for everyone | **System back** – users rerun, incidents resolve |
| Bot defect: raise, Add me, fix ready | Defect for the chosen task | **Fix released** – after moving the Jira ticket to In Testing |
| User can fix it (file in use) | File in use for the chosen user and task | **User closed the file** – then Rerun |
| Two tasks at once: busy vs stuck | Large file on one task, frozen bot on another (one user) | **Everything clean** |

The list at the bottom shows the runs on this PC as they happen: result, the answer GenieGuard showed, and whether the
run counted as the rerun of an open failure.

Times are real. For a shorter demo, lower the limits for the task in **Incidents → Long runs → Limits** (for
example long run after 2 min, hang after 3 min) – GenieGuard reads them before each start.

**Clean up:** **Admin → Pilot control → Delete the simulator's files** deletes what the PC simulator wrote to S3;
delete `C:\GenieSim\<employee no.>` for the local files. **Sign out** in the Genie Bot window deletes the saved key.
