# GenieGuard – C# starting skeleton

A small, runnable starting point for the Genie team. It does what `tools/genieguard-node/guard.js` does, in C#:
run ID → start the bot → watch process + log → on failure upload `log.txt` then `meta.json` → wait for the answer →
Rerun / Raise ticket / Close. See `docs/GENIEGUARD_FLOW.md` for the flow and `docs/GENIEGUARD_REQUIREMENTS.md` for
the contract.

| File | What it does | Requirements |
|---|---|---|
| `Guard.cs` | The whole flow; long-run reports to `incidents/watch/<run_id>.json`; limits from `status/dependencies.json` | FR-2, FR-6..FR-12, FR-16, FR-23, FR-25, FR-26 |
| `LogWatch.cs` | Watches the process tree (CPU of the bot + Excel / ICON client) and the log from outside; busy-but-silent = long run (never stopped); silent and idle = HANG; CRASH / ERROR_EXIT | FR-3..FR-5, FR-25 |
| `Mailbox.cs` | Folder or S3 mailbox (`AWSSDK.S3`) | – |
| `Models.cs` | The JSON files, field names as Genie Pulse expects | – |
| `AnswerPrompt.cs` | Console prompt – **replace with a WinForms window** (TopMost, own process, so it works when the bot is frozen) | UX-2 |

## Try it on one PC against a DEV Genie Pulse (local storage)

```powershell
dotnet run -- --mailbox folder:C:\GenieAI\backend\data\objectstore --bot IM --task "DMDS Bond Set-up" `
  --exe node --args "..\genieguard-node\bot.js --scenario locked --log {log}" --log-dir C:\Temp\GenieBot --hang-seconds 10
```

Long run (the bot is busy for 16 s without logging; GenieGuard reports every 3 s and does not stop it):
`--args "..\genieguard-node\bot.js --scenario slowok --log {log}" --hang-seconds 6 --long-run-seconds 3 --report-seconds 3`.
Limits on the command line are for trying it only; without them GenieGuard reads L2's limits per task from
`status/dependencies.json` (defaults 15 min long run, 30 min hang, report every 5 min).

Through Genie Pulse instead of S3 keys (PC simulator, DEV/UAT): `--mailbox pulse:http://localhost:8000` with the key
from **Admin → Pilot control → PC simulator key** in the `GENIE_SIM_KEY` environment variable. The PC simulator
uses a Python GenieGuard with the same flow and files (`tools/genie_pc_sim/genieguard.py`), so no .NET is needed
for demos.

With a real bot: `--exe C:\GenieBot\Tasks\IM\IM.exe --log-dir C:\GenieBot\Tasks\IM` (no `{log}` – GenieGuard finds the
newest `*_Log_*.txt` the bot writes). S3: `--mailbox s3:<bucket>/<prefix>`; credentials are the S3 keys the Genie
server already hands the wrapper (pass them to `AmazonS3Client`, never write them to a file).

## Still to do for production

- WinForms answer window (UX-2), tray icon, "Email support" fallback.
- Keep re-reading `status/<run_id>.json` while the window is open (ticket number, Add me, FIX_READY – FR-20, FR-21).
- Pre-flight banner from `status/dependencies.json` (FR-14); wrapper-start "check for fixes" (FR-20).
- Started from the wrapper's batch file instead of the bot `.exe`; code signing / antivirus allow-list.
