# Genie Bot PC simulator

The real chain, on one Windows PC, with real programs:

```
GenieBot.bat → wrapper (sign in, task menu, download) → GenieGuard (status strip + answer window) → bot (its own window)
                                                              │                                   │
                                                              └── incidents/ … via Genie Pulse ──┘ BOT_LOG/IM_SIM/ (end of run)
```

- **Nothing is picked from a list.** Failures happen for real reasons that the presenter sets up in **Test controls**:
  the input file open in Excel, the (fake) Pricing API returning 503 or not answering, bad input rows, a 20,000-row
  file, a defect build, a frozen bot.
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

1. Double-click **TestControls.bat** – keep it open (it also runs the fake Pricing API on `127.0.0.1:8765`).
2. Double-click **GenieBot.bat** – enter the Genie Pulse address, the key and the employee number, **Sign in**.
3. Pick a task, **Start task**. The first start downloads the task into `C:\GenieSim\<employee no.>\Tasks\<bot>\<task>\`.
4. Set up the next problem in Test controls, start the task again, and watch the bot, GenieGuard and the console.

Several users on one PC: open GenieBot.bat again and sign in as another 452xxxx user – each has its own folder and
its own GenieGuard. **Start with GenieGuard** off shows today's behaviour: only the bot, its log uploaded at the end,
and nothing at all when it hangs.

| To show | In Test controls, before **Start task** | What happens |
|---|---|---|
| User can fix it | Input file → **Open in Excel** (or **Lock**) | `IOException … being used by another process`; answer: close Excel and rerun. Close Excel, **Rerun** – the incident is resolved |
| Not the bot | Pricing API → **503** (or **Down** / **Slow**) | `WebException … Pricing API`; several users at once open an outage. Set it back to **OK**, rerun |
| Bot defect | Bot build → **Defect** | `NullReferenceException` while creating ICON records; Raise ticket / Add me for the next users |
| Data problems | Input file → **Bad rows** | `[WARNING] [DATA]` lines, *Partially Completed* – not a failure; L2 sees the data warnings in the console after the BOT_LOG scan |
| Long run | Input file → **Large (20,000 rows)** | about an hour of real CPU work with no new log line; window *Not Responding*; GenieGuard reports every 5 min (**Incidents → Long runs**) and never stops it |
| Hang | Freeze the bot → **While creating ICON records** | the UI thread blocks with no CPU; after 30 min idle GenieGuard stops it and uploads a HANG |

Times are real. For a shorter demo, lower the limits for the task in **Incidents → Long runs → Limits** (for
example long run after 2 min, hang after 3 min) – GenieGuard reads them before each start.

**Clean up:** **Admin → Pilot control → Delete the simulator's files** deletes what the PC simulator wrote to S3;
delete `C:\GenieSim\<employee no.>` for the local files. **Sign out** in the Genie Bot window deletes the saved key.
