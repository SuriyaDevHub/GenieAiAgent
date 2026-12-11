# GenieGuard – build, deploy and wrapper integration (W4)

GenieGuard is the small desktop helper that starts the Genie bot, watches it, and shows the user the answer from
the AI Support Service. It contains **no AI and no secrets of its own**. Design: `DESKTOP_INTEGRATION.md`,
file contract: `TECHNICAL_WORKFLOW.md` §7 and §16.

## 1. Projects (`desktop/`)

| Project | Target | What it holds |
|---|---|---|
| `GenieGuard.Core` | netstandard2.0 | All logic: log tailing, hang detection, S3 mailbox, session flow, file formats. No UI. |
| `GenieGuard` | .NET Framework 4.8 WinExe | `Program.cs` (arguments, process launch/kill), `WinFormsUi.cs` (tray, dialogs). 4.8 is built into Windows 11 – nothing to install. |
| `GenieGuard.Tests` | net8.0 xunit | 17 tests of the session flow with fake bot, clock, mailbox and UI. Run on any OS. |

```
cd desktop
dotnet build GenieGuard.sln -c Release      # produces GenieGuard/bin/Release/net48/
dotnet test GenieGuard.Tests
```

Output to ship: `GenieGuard.exe`, `GenieGuard.Core.dll`, `Newtonsoft.Json.dll`, `AWSSDK.Core.dll`, `AWSSDK.S3.dll`,
`GenieGuard.exe.config`, `GenieGuard.json`.

## 2. Wrapper change (the only Genie code change)

Today Wrapper.exe starts the task's exe directly. Change it to start GenieGuard, passing the same exe:

```
GenieGuard.exe --task "IM PROD" --exe "C:\Genie\Tasks\IMPROD\IMPROD.exe" --args "<the bot's own arguments>"
               [--mode unattended] [--log-folder "C:\Genie\Tasks\IMPROD\Logs"]
```

* GenieGuard **returns the bot's exit code**, so the wrapper's existing success/failure handling is unchanged.
* `--mode unattended` for scheduled / overnight runs (decision D-14). Without it, GenieGuard assumes attended when a
  user is logged on.
* If GenieGuard cannot start properly (bad config, no network, S3 refused) it **runs the bot exactly as today**
  (pass-through) and writes the reason to `%LOCALAPPDATA%\GenieGuard\guard.log`.
* Kill switches: `"Enabled": false` in `GenieGuard.json` (pure pass-through), and the server-side `kill_switch` in
  `status/dependencies.json` (stops automatic reruns on every machine at once).
* Roll-out per task: the wrapper only uses GenieGuard for tasks listed in the pilot (start with IM PROD).

## 3. Configuration (`GenieGuard.json`, shipped with the task download)

| Setting | Meaning | POC value |
|---|---|---|
| `Mailbox.Bucket` / `Prefix` | S3 bucket and environment folder | `uat/` in UAT, `prod/` in PROD |
| `Mailbox.Credentials` | How S3 keys are obtained – from the Genie server with the passkey (same way as the bot) | **contract needed, §5** |
| `HangMinutes` | No new log line for this long → hang | 15 (20 for IM PROD) |
| `StuckAfterErrorSeconds` | ERROR logged, then silence → stuck window | 120 |
| `StatusTimeoutSeconds` | How long to wait for the answer before falling back to "email support" | 120 |
| `AutoRerun` / `MaxAutoReruns` | Safe automatic rerun (only when the server says so) | true / 1 |
| `WriteStepMarkers` | Log text meaning ICON records are being written – no automatic rerun after this | **needed from Genie team** |
| `Tasks.<name>.LogFolder` | Where the task writes its log, relative to the exe folder | `Logs` |

No secrets in this file. The passkey is read from `env:GENIE_PASSKEY` or `file:<path>`, whichever the Genie
server already uses for the bot.

## 4. What GenieGuard writes / reads in S3

| Key | Direction | When |
|---|---|---|
| `incidents/incoming/<run_id>/log.txt` then `meta.json` | write | run failed, hung or stuck |
| `incidents/status/<run_id>.json` | read | answer for the user (polled every 5 s, up to 120 s) |
| `status/dependencies.json` | read | before launch (outage warning) and while waiting for recovery |
| `incidents/outcome/<failed run_id>.json` | write | the rerun after advice succeeded / failed (fix verification) |
| `incidents/submitted/<run_id>.json` | write | the user reviewed and submitted the pre-filled ticket |

The S3 key given to user machines should allow only `PutObject` on `incidents/incoming/*`, `incidents/outcome/*`,
`incidents/submitted/*` and `GetObject` on `incidents/status/*` and `status/dependencies.json` (decision D-16).

## 5. Open items before UAT

1. **Genie server S3-key endpoint contract** – URL, method, passkey field name, response field names and expiry.
   The field names are configurable, so only the values are needed.
2. **Write-step log messages** for IM PROD.
3. **Code signing / antivirus**: GenieGuard starts and stops processes and uploads files – ask the desktop team
   whether it needs signing or an allow-list entry before UAT.
4. **Distribution**: add the files in §1 to the IM PROD task package on the Genie server.

## 6. UAT test script (W4 exit)

| # | Scenario | Expected |
|---|---|---|
| 1 | Bot succeeds | Nothing shown; exit code 0 passed to wrapper |
| 2 | Bot fails with a known rule (e.g. file locked) | Answer dialog < 60 s; "Done – rerun now" reruns; incident shows *Fixed – rerun succeeded* |
| 3 | Rerun fails again | Incident in *Advice did not fix it* queue; user offered a ticket |
| 4 | Bot window freezes after an error | GenieGuard stops the bot after 120 s and reports it |
| 5 | Unknown error, user clicks Raise ticket | Ticket request in the *Tickets to raise* queue with masked comments |
| 6 | Unattended run fails, unknown | Ticket requested automatically, no dialog |
| 7 | Outage declared in console, user launches task | Warning before the bot starts |
| 8 | S3 unreachable | Bot runs as today; reason in guard.log |
| 9 | Pilot control in **shadow**, bot fails | No answer dialog – only "email support"; no rerun; no outage warning before launch; incident still appears in the console |
