# GenieGuard ↔ Genie Pulse – end-to-end flow

For the Genie Bot developers. It explains why GenieGuard is needed, how the run ID and `meta.json` are made, and
how every file moves through S3. It comes with three things you can run:

| What | Where | Needs |
|---|---|---|
| **Live flow page** – the reference GenieGuard runs a fake bot against the *real* Genie Pulse | `tools/genieguard-node` → `npm start` → http://localhost:5174 | Node 18+, a DEV Genie Pulse |
| **Replay page** – the same flow recorded, no server | `docs/genieguard-flow.html` (open in a browser) | Nothing |
| **C# skeleton** – the same logic as a .NET 8 console app | `tools/genieguard-csharp` | .NET 8 SDK |

## 1 · Why GenieGuard – the bot is not changed

The bot already writes a log and uploads it to `BOT_LOG/` at the end of a run. These are the gaps:

| Today, bot alone | Why it matters | GenieGuard fixes it by |
|---|---|---|
| The bot hangs (WinForms UI thread frozen), so the log is **never uploaded** | Genie Pulse never hears about the worst failures | Watching the bot process from outside; on a hang it stops the bot and uploads the log written so far |
| The log is uploaded only at the end | The diagnosis starts late, or never | Uploading on failure, straight away |
| No run ID | A rerun cannot be linked to the failure it repeats, so "did the fix work?" has no answer | A `run_id` per start, and `parent_run_id` on a rerun |
| No way to talk to the user | The answer stays in the console; the user calls support anyway | The answer window: steps, Rerun, Raise ticket / Add me, "fix ready" |
| No exit code, PC or mode details | A crash can't be told apart from a hang or a partial run, or attended from overnight | `meta.json` beside the log |
| A 2-hour run on a large file looks frozen | The user kills a healthy run or phones support; support can't see what the bot is doing | Checking CPU as well as the log: a busy bot is reported to L2 as a long run and never stopped |

**GenieGuard is a separate process with its own window.** When the bot's window says *Not Responding*, GenieGuard
still works. That is the whole point: it cannot be built inside the bot.

## 2 · Where GenieGuard sits

```mermaid
flowchart LR
  W["Wrapper batch file<br/>(task menu)"] -->|starts| G["GenieGuard.exe"]
  G -->|starts + watches<br/>process & log| B["Bot .exe (unchanged)"]
  G <-->|"JSON + log files"| S[("S3 mailbox<br/>incidents/ · status/")]
  S <--> P["Genie Pulse server<br/>masks · diagnoses · Jira · email"]
```

The wrapper starts GenieGuard instead of the bot; GenieGuard starts the bot with the same arguments.

## 3 · The run ID and meta.json

**Run ID (FR-2):** GenieGuard makes a new GUID without dashes for **every** start, e.g. `6f1c2a9e4b7d4e0f9a21c3d4e5f60718`
(`Guid.NewGuid().ToString("N")`). Every file about that run is named after it. A rerun gets a **new** run ID and
carries the failed run's ID as `parent_run_id` – that link is how Genie Pulse learns that a fix worked.

**meta.json** – written only on a failure, **after** `log.txt`:

| Field | Where GenieGuard gets it |
|---|---|
| `run_id` | Made at the start (above) |
| `parent_run_id` | The failed run when the user clicked Rerun, or the open failure of this task in `open.json`; else `null` |
| `bot`, `task` | The wrapper's task menu choice |
| `bot_version` | The bot `.exe`'s file version (`FileVersionInfo`) |
| `user_id` | Windows login = employee number (`Environment.UserName`) |
| `machine` | `Environment.MachineName` |
| `mode` | `attended`, or `unattended` for scheduled / overnight runs (a wrapper flag) |
| `failure_type` | `ERROR_EXIT` (exit code ≠ 0 or an `[ERROR]` line), `HANG` (log silent too long), `CRASH` (exit ≠ 0, no error line, no "Bot Run Completed") |
| `exit_code` | `Process.ExitCode`; `null` when GenieGuard stopped a hung bot |
| `last_step` | The last `[INFO]` line of the log |
| `write_step_reached` | Did the bot start writing to ICON? If yes, Genie Pulse does not offer an automatic rerun (duplicates) |
| `started_at`, `ended_at`, `utc_offset` | The PC's clock, with its offset |

## 4 · The flows

### A failure, the answer, a rerun that works

```mermaid
sequenceDiagram
  participant U as User
  participant B as Bot
  participant G as GenieGuard
  participant S as S3 mailbox
  participant P as Genie Pulse
  G->>S: read status/dependencies.json, users/<emp>/open.json (pre-flight)
  G->>B: start (run_id = R1)
  B-->>G: log lines … [ERROR] … exit 1
  G->>S: incidents/incoming/R1/log.txt
  G->>S: incidents/incoming/R1/meta.json (= upload complete)
  G->>U: "Checking the problem…"
  P->>S: picks up R1 (every 15–30 s), masks, diagnoses
  P->>S: incidents/status/R1.json (answer)
  G->>U: answer window (steps, Rerun)
  U->>G: Rerun
  G->>B: start (run_id = R2, parent_run_id = R1)
  B-->>G: … Bot Run Completed, exit 0
  G->>S: incidents/outcome/R1.json {result: success, rerun_run_id: R2}
  P->>P: incident resolved · the answer is proven to work
```

### The bot hangs – the case nobody sees today

```mermaid
sequenceDiagram
  participant B as Bot
  participant G as GenieGuard
  participant S as S3 mailbox
  participant P as Genie Pulse
  B-->>G: last log line, then silence (window "Not Responding")
  Note over G: no new line AND no CPU activity for 30 min = HANG (busy but silent = long run, see below)
  G->>B: kill
  G->>S: log.txt (as written so far), meta.json {failure_type: HANG, exit_code: null}
  P->>S: status/R1.json – "The bot stopped responding" + steps
```

Without GenieGuard the same run uploads **nothing**: the bot never reaches its end-of-run upload.

### A bot defect: ticket, fix, "fix ready"

```mermaid
sequenceDiagram
  participant U as User
  participant G as GenieGuard
  participant S as S3 mailbox
  participant P as Genie Pulse
  participant J as Jira / L2
  P->>S: status/R1.json – "The bot needs a fix" (Raise ticket offered, no rerun: records were being written)
  U->>G: Raise ticket
  G->>S: incidents/submitted/R1.json
  P->>J: one ticket for the known issue (next users get "Add me to GIAT-xx")
  P->>S: status/R1.json updated – ticket.key = GIAT-xx
  J->>P: L2 moves the ticket to In Testing
  P->>S: status/R1.json state = FIX_READY · email to each affected user
  G->>U: "A fix is ready – please run the task again" (FR-20: re-read at wrapper start)
  U->>G: Rerun → outcome/R1.json success
```

### A long run – busy for an hour, then finishes (or fails)

Large inputs keep the bot busy for 1–2 hours with the same last log line, and Windows shows the window as *Not
Responding* because the work runs on the UI thread. So log silence alone cannot mean "hung".

```mermaid
sequenceDiagram
  participant B as Bot (+ Excel / ICON client)
  participant G as GenieGuard
  participant S as S3 mailbox
  participant P as Genie Pulse
  participant L as L2
  B-->>G: "Creating ICON records", then silence – CPU still busy
  Note over G: silent 15 min but busy = LONG RUN – never stopped
  loop every 5 min
    G->>S: incidents/watch/R1.json (minutes running, silent, busy, last step, progress)
    P->>S: reads it – Long run LR-n (L2 only; no answer, no user e-mail, no ticket)
  end
  L->>P: user calls "is it stuck?" → Incidents → Long runs → "busy 1 h 26 min, 18,000 / 20,000"
  alt completes
    B-->>G: Bot Run Completed, exit 0
    G->>S: watch/R1.json phase = completed → LR-n Finished
  else fails
    B-->>G: [ERROR] … exit 1
    G->>S: log.txt + meta.json with the SAME run ID R1 → normal incident, linked to LR-n
  else goes quiet (no CPU) for 30 min
    G->>B: kill → upload as HANG (same run ID)
  end
```

The team gets one e-mail per run when it passes the hard limit (3 h), goes quiet, or GenieGuard stops reporting
(PC off). L2 sets every limit per bot task in Genie Pulse (**Incidents → Long runs → Limits**); GenieGuard reads them
from `status/dependencies.json` before each start, so no new GenieGuard release is needed.

### A system is down (outage)

Genie Pulse opens **one** outage incident for everyone, writes it into `status/dependencies.json`, and answers each
user "Pricing API is down – support knows". Before the next start, GenieGuard's pre-flight shows the banner. When the
system is back, the answers change and the users rerun.

## 5 · From the Node reference to C#

| Node (`guard.js`) | C# (`tools/genieguard-csharp`) |
|---|---|
| `newRunId()` – `randomUUID()` without dashes | `Guid.NewGuid().ToString("N")` |
| `spawn(bot)` | `Process.Start(new ProcessStartInfo(exe, args))` |
| `watch()` – poll log size, `child.on("exit")` | `LogWatch.WatchAsync` – `FileInfo.Length`, `Process.HasExited`, `Kill(entireProcessTree: true)` |
| `treeCpu()` – busy or idle? bot + child processes | `LogWatch.TreeCpu` – `Process.TotalProcessorTime`, `Win32_Process.ParentProcessId` (System.Management) |
| `report()` – `incidents/watch/<run_id>.json` | `Guard.ReportAsync` |
| read the log while the bot has it open | `new FileStream(path, …, FileShare.ReadWrite)` |
| `classify()` | `LogWatch.Classify` |
| `store.put()` / `get()` | `AmazonS3Client.PutObjectAsync` / `GetObjectAsync` (`Mailbox.cs`) |
| `upload()` – log.txt, then meta.json | `Guard.RunAsync` – same order |
| `waitForAnswer()` – re-read `status/<run_id>.json` | `WaitForAnswerAsync` (keep re-reading while the window is open) |
| answer window | WinForms `Form` with `TopMost = true` in GenieGuard's own process |

## 6 · Running the demo (presenter)

1. Start DEV Genie Pulse with intake on, then the flow page:
   ```powershell
   # backend: GENIE_INTAKE_ENABLED=true, GENIE_STORAGE_BACKEND=local (or s3)
   cd tools\genieguard-node
   npm install          # only needed for S3
   node server.js --root ..\..\backend\data\objectstore
   # S3:  node server.js --store s3 --bucket <service bucket> [--prefix uat/] [--endpoint <S3 endpoint>]
   ```
   For S3, the AWS SDK uses this PC's usual AWS credentials (profile or SSO). Nothing is saved by the tool.
2. Open http://localhost:5174. The page runs only on this PC (127.0.0.1).
3. Suggested order (about 10 minutes):
   - **Bot hangs, GenieGuard off** – nothing arrives in S3; Genie Pulse sees nothing. *"This is today."*
   - **Bot hangs, GenieGuard on** – GenieGuard stops it, uploads log + meta; the answer appears. Click `meta.json`.
   - **Input file open in Excel** – rule answer in seconds; **Rerun – it works**; show `outcome/<run>.json` and the run ID trail.
   - **Bot defect** – no rerun offered (records were being written); **Raise ticket**; in gojira move the ticket to
     In Testing → the window changes to "A fix is ready" (or use **Wrapper start: check for fixes**).
   - **Large file – slow but finishes** – the bot window says *Not Responding*, but GenieGuard sees the CPU busy,
     does not stop it, and writes `watch/<run>.json` every few seconds (5 min in real life). Open the console's
     **Incidents → Long runs**: L2 sees it with no user contact. Then **Large file – slow, then fails**: same run ID,
     the incident links to the long run.
   - **Overnight run** tick box – no window; the ticket is raised automatically when the answer says so.
4. Runs are marked `simulated` (never proof that a fix worked; Reset removes them). Use `--real` to turn that off.
5. No Genie Pulse at hand? Open `docs/genieguard-flow.html` – the same flow, recorded.

Rebuild the replay after changing the scenarios or GenieGuard code: `npm run replay` in `tools/genieguard-node`.
