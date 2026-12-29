# Genie Bot log format – what Genie Pulse needs

Dec 17, 2026 · Genie Pulse team

Genie Pulse diagnoses a failed bot run only from its log file, so every Genie bot must write logs in the format below. A log that breaks these rules is skipped or diagnosed wrongly, and the user gets no L1 resolution.

## Who this is for

The Genie bot developers. Use it when adding logging to a new bot or task, or when changing an existing one. All values in the examples are fake (employee number 90000001, ISIN XS0000000001).

## Where logs go: S3 folder and file name

Each run writes one log file to S3 under this key:

```
BOT_LOG/<Bot>/<Task>/<yyyy>/<Month>/<EmployeeNo>_Log_<ddMonyyyy> <hh.mm.ss>_<AM|PM>.txt
```

Example: `BOT_LOG/IM/DMDS Bond Set-up/2026/December/90000001_Log_16Dec2026 10.12.03_AM.txt`

| Part | Rule | Why Genie Pulse needs it |
| --- | --- | --- |
| Bot | Bot name, e.g. `IM` | Groups incidents and rules by bot |
| Task | The task name exactly as in the task menu; never empty | Write steps, known issues and rules are per task |
| yyyy / Month | Year and full English month, e.g. `2026/December` | Lets the scan read only the dates asked for |
| EmployeeNo | The Windows login (employee number) of the person who ran the bot | Identifies the user and links a rerun to the earlier failure |
| Date and time | Start of the run, `16Dec2026 10.12.03_AM` | Orders runs; the next run of the same user and task is the rerun |

- **One file per run.** Don’t append several runs to one file.
- **Upload when the run ends,** including when it fails. GenieGuard will upload it if the bot hangs.
- **Encoding:** UTF-8 is preferred. UTF-8 with BOM and UTF-16 are also read.
- **Not supported:** the old name `_<EmployeeNo>_Log File.txt` with no time. These files are listed as “do not follow the pattern” and are not processed.

## The wrapper's own log

The wrapper writes its own log before any bot exists, so wrapper failures (a refused bot download, the Genie server unreachable, a failed copy) are only seen there.

- **On the PC:** one file per bot launch, `C:\GenieWrapper_<ENV>\<Bot>_<date time>.txt` (e.g. `C:\GenieWrapper_UAT\IM_29Dec2026 10.12.03_AM.txt`), written line by line.
- **In S3:** `Wrapper_logs/<Bot>/<yyyy>/<Month>/<file>` – the bot-log layout without a task folder. Genie Pulse picks files by their last-updated time, so the file name may stay as it is.
- **Same line format as bot logs** (below), and these first lines, because the file name is not used:

```
12/29/2026 10:12:03 AM	[INFO] : Genie Wrapper triggered;
12/29/2026 10:12:03 AM	[INFO] : Version : Ver. 2.3.0;
12/29/2026 10:12:03 AM	[INFO] : Logged in user : 90000001;
12/29/2026 10:12:03 AM	[INFO] : Environment : UAT;
12/29/2026 10:12:05 AM	[INFO] : Bot selected : IM;
12/29/2026 10:12:05 AM	[INFO] : Downloading bot IM from the Genie server;
12/29/2026 10:12:06 AM	[ERROR] : Genie.Wrapper.BotAccessException: Bot download refused – user is not entitled to bot 'IM' (403 Forbidden).;
```

- **Must have:** the `Logged in user` line (the employee number), the `Bot selected` line, one line before each download, and an `[ERROR]` line with the exception type and, for HTTP errors, the status code. Never a password, key or token.

## Line format: timestamp and level

Every line starts with the timestamp, then a tab, then the level in square brackets, then `:` and the message:

```
MM/dd/yyyy h:mm:ss AM|PM<TAB>[LEVEL] : message;
```

Example: `12/16/2026 10:12:09 AM	[ERROR] : Pricing API returned (503) Service Unavailable;`

- **One event per line.** Only stack-trace lines may follow without a timestamp (see Errors).
- **The level comes straight after the timestamp.** Genie Pulse also finds `[ERROR]` later in a line, but the position after the timestamp is the reliable one.
- **Use these level words only:** `INFO`, `DEBUG`, `WARNING` (or `WARN`), `ERROR`, `FATAL`. Upper or lower case both work.
- **Also accepted:** ISO timestamps such as `2026-12-16 10:12:09 [ERROR] message`. Keep one style per bot.
- The trailing `;` is optional.

## Levels and what each one triggers

The level decides what Genie Pulse does with the line, so pick it by who has to act.

| Level | Use it when | What Genie Pulse does |
| --- | --- | --- |
| `[INFO]`, `[DEBUG]` | Progress: step started, record processed | Used as breadcrumbs and to find the last step reached; never an error, even if the text contains the word “error” |
| `[ERROR]`, `[FATAL]` | The user is blocked or an item failed (missing file, app not responding, API down, login failed) | Creates an incident and gives the user an L1 resolution; can raise a Jira ticket |
| `[WARNING]` or `[WARN]` | A code problem the bot recovered from (retry needed, fallback used, slow screen) | Records a code finding for the developers; no incident, no user message |
| `[WARNING] [DATA]` | A problem in the user’s input data; the bot skipped it and carried on | Records a data warning in the console only; no incident, ticket or email |

If an `[ERROR]` is one the developers expect, L2 can mark it **treat as a warning** in Runbooks → Known-error rules. A finished run whose only errors are expected ones is then handled like `[WARN]`. Logging it as `[WARN]` in the bot is still the better fix.

If a run has errors and still writes a completion line, it counts as **partial success**: the incident is raised for the failed items only.

## Errors and stack traces

An error line must say what failed and why in one sentence. Write the full .NET exception type and its message, then the stack trace on the following lines:

```
12/16/2026 10:12:09 AM	[ERROR] : System.IO.IOException: The process cannot access the file 'Bond_Input.xlsx' because it is being used by another process.;
   at Genie.IM.BondSetup.InputReader.Open(String path) in InputReader.cs:line 42
   at Genie.IM.BondSetup.Runner.Run() in Runner.cs:line 118
```

- **Exception type first** (`System.IO.IOException`, `System.TimeoutException`, `OpenQA.Selenium.WebDriverException`). Rules and the knowledge base match on it.
- **Stack lines** start with spaces and `at`, with no timestamp, straight after the error. They stay attached to that error.
- **One `[ERROR]` per failed item,** with the item in the message, e.g. `... for ISIN=XS0000000001`. Repeats of the same error are grouped, so don’t suppress them.
- **Name the system** that failed (ICON, Fidessa, Pricing API, Excel). It is what tells a service outage apart from a user problem.
- **Don’t log a generic message** such as `Error occurred` or `Exception` alone. Genie Pulse cannot diagnose it.
- Personal data in messages is masked before any AI call, but log only what is needed to find the item.

## Data warnings: \[WARNING\] \[DATA\]

Tag a warning with `[DATA]` when the cause is the user’s input and the bot carried on. These stay in the console for L2; the user is not emailed.

```
12/16/2026 10:12:20 AM	[WARNING] [DATA] : Duplicate ISINs present in input: 3;
12/16/2026 10:12:21 AM	[WARNING] [DATA] : Missing value in column 'Coupon' for 2 rows;
```

- **`[DATA]` comes right after `[WARNING]`,** before the message.
- **Say what is wrong and how many,** not every value. Three duplicate ISINs is one line, not three.
- **If the bad data stops the run,** log `[ERROR]` instead. The incident then notes that it was likely caused by input data.
- Untagged legacy warnings are matched by keywords such as “duplicate ISIN” or “missing value” (editable by L2), but the tag is the reliable way.

## Start, step, write-step and completion lines

These `[INFO]` lines tell Genie Pulse where the run got to and whether a rerun is safe.

| Line | Exact wording | Used for |
| --- | --- | --- |
| Run start | `<Bot> Bot triggered`, e.g. `IM PROD Bot triggered`, in the **first 5 lines** | Marks the start of a run; GenieGuard reads the bot name here |
| Task | `Task : <name>`, e.g. `Task : MF Task`, in the **first 5 lines** | GenieGuard and Genie Pulse read the task name here – the bot shows its own task list, so this is how GenieGuard learns which task runs |
| Version | `Version : 4.2.1` | Shows which bot build failed; a fix can be tied to a version |
| Step | Starts with Running, Opening, Checking, Processing, Creating, Saving, Submitting or Updating | The last step reached, shown to L2 and the user |
| Write step | The task’s write-step message, e.g. `Creating ICON record` | Once logged, Genie Pulse tells the user not to rerun blindly, because records may already exist |
| Progress (optional) | `Processed 500 / 20000` | Shown to L2 for long runs (Incidents → Long runs) |
| Completion | `Bot Run Completed` or `Bot Run Partially Completed` | With errors in the same run, marks it as partial success: the bot finished and only some items failed |
| Selections (forms) | `Selected <field> : <value>`, e.g. `Selected Fund : Sample Fund A` | Shown to L2: what the user picked when "nothing was found" |
| Cancelled | `User cancelled the task`, then `Bot Run Cancelled` | The user pressed Cancel on the task's form: not a failure, no incident |
| Waiting (optional, later) | `Waiting for user input: <form name>` | Not needed today – GenieGuard asks Windows whether the window still responds (FR-28). If added, GenieGuard knows without asking |

- **One new log file per task run,** in the task's folder under the bot's folder, even when the user runs several tasks in the same bot window. GenieGuard treats each new file as a new run.
- **Log the write step just before writing,** not after. Otherwise a failure during the write looks safe to rerun.
- **Tell Prod Support the write-step message for each new task.** L2 enters it in Bots & tasks.
- **Optional, recommended for large inputs: log progress every few hundred items,** for example `Processed 500 / 20000` (the exact words `Processed`, the count, `/`, the total). A bot that works through a big file can be silent for an hour or more. Without progress lines GenieGuard and L2 can only say "busy" (the CPU is in use); with them, L2 can tell a user "18,000 of 20,000 done – about 10 minutes left". It also makes the log grow, so the run is never mistaken for a hang. Every 500 items or every few minutes is enough – not every item.
- **Tasks with a form or file list:** log what the user picked (`Selected …`) before working, and end a Cancel with `Bot Run Cancelled` and no `[ERROR]` line. When nothing is found for the selection, raise an error whose text says so (e.g. `NoRecordsException: No records found for Fund=…`): Genie Pulse then tells the user to check the selection.
- **Always log the completion line,** also after a partial success. Without it, a run with errors is treated as stopped part-way. Other wordings such as “Process completed successfully” are also recognised.

## Full sample logs

Four complete runs of one task, with fake values. Copy the shape, not the wording.

**1. Clean run** – no action, closes any open incident of this user and task as “rerun worked”.

```
12/16/2026 10:12:03 AM	[INFO] : IM Bot triggered;
12/16/2026 10:12:03 AM	[INFO] : Version : 4.2.1;
12/16/2026 10:12:05 AM	[INFO] : Opening input file Bond_Input.xlsx;
12/16/2026 10:12:08 AM	[INFO] : Processing 25 rows;
12/16/2026 10:12:30 AM	[INFO] : Creating ICON record for ISIN=XS0000000001;
12/16/2026 10:14:02 AM	[INFO] : Bot Run Completed;
```

**2. Failed run** – incident and L1 resolution for the user.

```
12/16/2026 10:12:03 AM	[INFO] : IM Bot triggered;
12/16/2026 10:12:03 AM	[INFO] : Version : 4.2.1;
12/16/2026 10:12:05 AM	[INFO] : Opening input file Bond_Input.xlsx;
12/16/2026 10:12:09 AM	[ERROR] : System.IO.IOException: The process cannot access the file 'Bond_Input.xlsx' because it is being used by another process.;
   at Genie.IM.BondSetup.InputReader.Open(String path) in InputReader.cs:line 42
   at Genie.IM.BondSetup.Runner.Run() in Runner.cs:line 118
```

**3. Partial success** – incident for the failed item only; the write step was reached, so the user is warned before rerunning.

```
12/16/2026 10:12:03 AM	[INFO] : IM Bot triggered;
12/16/2026 10:12:30 AM	[INFO] : Creating ICON record for ISIN=XS0000000001;
12/16/2026 10:12:41 AM	[ERROR] : System.TimeoutException: ICON did not respond within 60 seconds for ISIN=XS0000000002;
12/16/2026 10:13:55 AM	[INFO] : Bot Run Partially Completed;
```

**4. Completed with warnings** – no incident; one code finding and one data warning in the console.

```
12/16/2026 10:12:03 AM	[INFO] : IM Bot triggered;
12/16/2026 10:12:15 AM	[WARNING] : ICON screen slow to load, retried 2 times;
12/16/2026 10:12:20 AM	[WARNING] [DATA] : Duplicate ISINs present in input: 3;
12/16/2026 10:14:02 AM	[INFO] : Bot Run Completed;
```

## Checklist for each bot and task

- [ ] Log file name and S3 folder follow the pattern, with the task folder present
- [ ] One log file per run, uploaded at the end of the run, also on failure
- [ ] Every line starts with the timestamp and a level in square brackets
- [ ] `[ERROR]` only when the user is blocked or an item failed; exception type, system name and item in the message
- [ ] Stack trace lines straight after the error
- [ ] `[WARNING]` for recovered code problems; `[WARNING] [DATA]` for input problems
- [ ] Run start, version and completion lines logged
- [ ] Write-step message logged just before writing, and sent to Prod Support
- [ ] For tasks with large inputs: a `Processed N / total` line every few hundred items (optional)
- [ ] No passwords, tokens, keys or connection strings in any line
- [ ] Prod Support told before the log format or a write-step message changes

Test a new or changed task before release: upload a sample log in Genie Pulse under **Log intake → Try a log** and check that the errors, last step and write step are found.
