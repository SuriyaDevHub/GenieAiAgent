# Incident lifecycle

```
Detected → Diagnosed → L2 decision → Rerun → Resolved
                                       └─ failed → "Advice did not fix it" (back to Needs review)
                                       └─ no rerun in 2 days → Closed ("No rerun within 2 days")
```

## Statuses (Incidents → status tabs)

| Tab | States | Meaning |
|---|---|---|
| Needs someone | Answer sent – L2 to check, Advice did not fix it, Ticket requested / raised | L2 has something to do, or a ticket is open |
| Waiting for rerun | Waiting for rerun, Ticket resolved – waiting for rerun | Nothing to do: the user's next run of the task confirms the fix |
| Resolved | Fixed – rerun succeeded | The advice worked |
| Closed | Closed | No rerun within 2 days, or closed by hand |

Trusted answers (known-error rule, L2-approved answer, outage, verified past fix) go straight to **Waiting for rerun**.
AI suggestions and unidentified errors wait for an L2 decision first.

## The L2 decision (one click)

| Choice | Records | Then |
|---|---|---|
| Correct – use it for everyone | review = correct, answer saved for this error signature | waits for the rerun |
| Correct – this case only | review = correct | waits for the rerun |
| Wrong | review = wrong + right category; optionally the corrected answer is saved for everyone | waits for the rerun |

The decision never closes the incident. A saved answer shows **approved – not yet proven** until a user's rerun succeeds
with it, then **proven by N successful reruns**. After 3 failed reruns it is switched off automatically. Editing the
answer resets the count.

## How the rerun is detected

- **GenieGuard runs:** GenieGuard reports the outcome of the linked rerun.
- **Bot log folder (DEV/UAT now):** the next log of the **same bot, task and user** within 2 days is the rerun. A log
  with no error = success; the same error again = failed; a different error = not counted.

## Closing by hand

Only needed for duplicates or test runs. If the user's rerun fails within 2 days of a manual close, the incident reopens
as **Advice did not fix it**. Automatic "no rerun" closes are final.

Jira keys anywhere in the console open the ticket in Jira (address from the existing `GENIE_JIRA_BASE_URL` /
`GENIE_JIRA_BROWSE_URL`; plain text if neither is set).

## When a later log counts as the rerun

The next log of the same bot, task and user (within 2 days) is treated as the rerun of the last failure only if:

- it **started after the incident was diagnosed** – runs from before the advice existed (for example old logs loaded
  into a new database) are separate incidents, grouped by known issues instead;
- for a **failed** rerun, the user could actually have seen the advice: not in DEV and not in shadow mode. There a
  new failure never marks the advice as "did not fix it". A clean run still resolves the incident.

Incidents wrongly marked *Rerun failed* by older versions are put back to *Diagnosed* (or *Waiting for rerun* when
L2 had decided) once at startup; each repair is in the Audit log.

## Clean runs that prove nothing (Dec 2026)
A clean next run of the same bot, task and user counts as **"the advice worked"** only when the user really saw
the advice (UAT / pilot / PROD, not in shadow mode) and no L2 ticket has taken over. Otherwise it is recorded as
**clean_run**:
* DEV / shadow mode: the incident closes as *"Clean run – the user had not seen the advice"*. No "proven" count,
  no AI rule suggestion.
* The incident belongs to an open L2 ticket (its own or its known issue's): the incident stays with L2; the known
  issue's daily Jira summary says how many affected users have since run the task cleanly. A new failure with the
  same error is just another occurrence on that ticket, not "advice failed".
* After a known issue's ticket is moved to Done, a clean run still confirms L2's fix as before.

At startup the service repairs incidents an older release marked "advice worked" in these cases, and gives back
the "proven" counts and AI suggestions they created (Audit log: `incident.repair`).


## When an error comes back after its ticket was closed (regression)

Checked for every new failure, against tickets closed in the last `known_issue_regression_days` (30):

- **Known-issue ticket** closed as fixed, or closed without a fix → the known issue becomes **Regression**.
- **Ticket raised for a single incident** (same bot, same error signature) → a known issue in **Regression** is created
  around the old ticket, its incidents and the new one.

Then:
1. The Genie team (GENIE_PROD_SUPPORT_EMAIL + CC) gets **one** email: "Regression: GIAT-xx came back". Further repeats go
   into the daily Jira summary comment, not new emails.
2. The user is told "This problem came back after GIAT-xx was closed. Genie L2 support has been alerted – you do not need to
   raise a ticket." No ticket is offered.
3. L2 decides in Known issues:
   - **Reopen GIAT-xx** – the service adds a comment (runs and users since it was closed). It never changes the ticket's
     status: L2 moves it out of Done in Jira. The sync keeps following the ticket.
   - **Raise a new ticket** – it names the old one, is linked to it in Jira ("relates to"), and both get a comment.
4. Users who failed since the ticket was closed are then emailed the "known issue" message with the ticket key.

At start-up, failures from the last 30 days that came back after their ticket was closed but were treated as new ones are
found (exact error match only) and flagged the same way – one team email per issue.

The incident page shows the real Jira status of the ticket that follows it (its own or its known issue's), e.g.
"Done (Fixed)". Known issues: **Not finished** = to confirm, L2 working, regression, closed without fix; **Fix released –
waiting for reruns** is a separate filter.

## Known issue fix "In Testing" (Dec 2026)

L2 writes **L2 RCA** and **L2 Resolution** in the known issue's Jira ticket and moves it to **In Testing**
instead of Done. Genie Pulse then follows the reruns. It never changes the ticket's status itself.

```mermaid
flowchart TD
  A[L2: RCA + Resolution, ticket → In Testing] --> B[Known issue: In testing · round n]
  B --> C[ONE email per affected user: fix ready – please rerun<br/>one team email · counts-only Jira comment]
  C --> D{Reruns per user and task}
  D -- clean run --> E[User passed]
  D -- same error again --> F[Failed in testing]
  F --> G[Team alerted · user told 'support knows, no need to report'<br/>ticket stays In Testing – L2 moves it back]
  G --> H[L2 reworks, back to In Testing → round n+1, new emails]
  E --> I{All users passed?}
  I -- yes --> J[All reruns passed: team emailed with rerun numbers<br/>to move the ticket to Done by hand]
  I -- not yet --> K[1 business day: one reminder to users still waiting<br/>2 business days: team told, closes by hand]
  J --> L[L2 moves ticket to Done → known issue resolved<br/>no second email to users]
  K --> L
```

| Step | What happens |
|---|---|
| Ticket reaches In Testing | Known issue → *In testing*. Its open incidents wait for reruns. Each affected user gets **one** email, however many incidents they had, naming each of their tasks. The team gets one email and Jira gets a counts-only comment. |
| Clean rerun | That user and task passed. Their older incidents of the same task are covered too. |
| Same error again (any user) | → *Failed in testing*. One team email and one "still not fixed – support has been told" email per user per round. The run status shows no ticket offer. The ticket stays in In Testing. |
| A different error | Not counted against the fix. |
| Every user passed | → *All reruns passed – move to Done*. The team gets one email with the numbers (users passed, clean reruns, tasks) and a Jira comment. |
| Users still waiting | One reminder after 1 business day (L2 can also click **Send reminder**). After 2 business days the team is told and closes the ticket by hand. Testing incidents are not auto-closed as "did not rerun". |
| L2 moves the ticket back (not Done) | Known issue → *Confirmed*. The next In Testing starts a new round with new emails. |
| L2 moves the ticket to Done | Known issue resolved (or *closed – not fixed* for Won't Do and similar). Users are not emailed again. |

Settings live in the database, under **Known issues → In Testing settings** (managers): the Jira status name(s), the
reminder delay and the team notice delay. No `.env` change is needed. Moving a ticket straight to Done still works the
old way ("fixed – please rerun" to every user).

## Log levels, partial success and code findings (Dec 2026)

The Genie team's logging convention, as read by Genie Pulse:

| Line after the timestamp | Meaning | What Genie Pulse does |
|---|---|---|
| `[ERROR]` or `[FATAL]` | User-end problem that stopped an item or the run | Incident, as before |
| `[WARN]` / `[WARNING]` | Code issue that did not stop the run | **Code finding** for L2 – no user incident, no user message |
| none of the above | Clean run | Counts as a rerun for an earlier incident of the same user and task |

Only the level counts. The words "error" or "exception" inside an `[INFO]` message never fail a run.

**Partial success.** If the log has `[ERROR]` lines *and* a completion line ("Bot Run Completed", "Partially Completed", "Process completed", "Task finished" …), the incident is marked **Partly completed**. The user message starts "The bot run finished, but N item(s) reported an error and were not processed", and the incident page shows a *Partly completed* badge.

**Code findings** (Incidents → Code findings, L2 and managers):
- `[WARN]` lines are grouped by bot and normalised message (one finding per distinct warning), with counts, users, tasks and recent runs.
- L2 can add a cause and fix, then **Acknowledge**, **Mark fixed** or **Ignore (noise)**.
- **Raise Jira ticket** creates one ticket per finding in the standard layout, counts only, reference `CF-<n>`. When that ticket reaches Done the finding becomes *fixed*; if the warning shows up again it reopens as *acknowledged*.
- A finding with an L2 fix becomes a Tier A knowledge-base document (import "Code findings (L2)"). It is used for answers after the next **Build index**, and removed again if the fix is cleared or the finding ignored.

## Known-error rules: simple editor, built-in .NET rules and "treat as a warning" (Dec 2026)

**Runbooks → Known-error rules** asks three questions:

1. **When the error looks like…** – pick a common .NET exception (or type the name from the log) and, optionally, words from the message.
2. **It is…** – something on the user's PC · a problem in the user's input · a login or permission problem · another system is down or slow · a fault in the bot · **expected by the developers – treat as a warning**.
3. **Tell the user…** – pre-filled with the plain text for the choice in step 2; the plain-language check runs as you type.

Everything else (rule ID, description, regex conditions, bots / tasks, rerun safe, system for outage detection) is under **Advanced**. **Test on the last 30 days** is still there.

**Built-in rules.** 36 rules ship in `config/rules.yaml` and cover the usual C# errors: SQL deadlock / unavailable, HTTP 5xx, timeouts, TLS, connection failures, Citrix / SAP / Bloomberg not ready, locked account, missing permission, login rejected, file in use, disk full, Excel busy or refusing (0x800A03EC), missing input sheet / column, wrong format, empty input, missing bot files, out of memory, window or screen element not found, run stopped, hang, and the bot-defect group (NullReference, ArgumentNull, ArgumentOutOfRange, IndexOutOfRange, KeyNotFound, InvalidOperation, missing config, NotImplemented). They show a **Built-in** badge. New built-in rules are added once, right after the rule they follow in the file; rules L2 edited, switched off or reordered are never changed.

**Treat as a warning.** For exceptions the developers expect (the bot logs `[ERROR]` but handles it). If a run **finished** ("Bot Run Completed" or similar) and its only `[ERROR]` lines match such a rule, there is no incident and no user message – the lines become a code finding for L2. If the bot **stopped**, it is still an incident, but the expected error is never picked as the cause. Hang, crash and killed runs can't be turned into warnings.

## Testing reruns without GenieGuard (DEV / UAT)

- **By S3 file time:** in DEV and UAT, the next log for the same user and task, ordered by the time in the log file name, counts as the rerun, even when it is loaded later. Put a clean log in the same task folder with the same employee number and a later time, then Scan → Process. Pilot and PROD keep the stricter rule (only logs that arrive after the incident).
- **Upload as rerun:** on the incident page, *Test a rerun (DEV / UAT)* (L2 and managers). The uploaded file is treated as this user's next run of this task:
  - clean or warnings only → **rerun worked**; the incident resolves and, for a known issue in testing, the user counts as passed;
  - the same `[ERROR]` → **rerun failed** (In Testing failure emails go out);
  - a different `[ERROR]` → a **new incident**, not counted against the fix.
  Uploads are recorded in the Audit log and never count towards "proven" answers or AI learning.

## Known issues are decided in one place

- An incident that belongs to a known issue (not dismissed) no longer appears on its own in L2 Review. L2 Review shows a **Known issues to decide** table instead, and the incident page links to the known issue rather than showing the decision panel.
- The known issue page has a **Why these runs are grouped** card: the matching rule or error, the common error text, how far it has spread (runs, users, tasks), the diagnosed categories, and the error variants when they were grouped by similarity.

### Checking the L1 answer of a known issue

On the known issue page, **L1 answer check** shows the L1 answer(s) the grouped runs got (category, steps, and whether a rule, the KB or the AI answered). L2 judges it once for the whole group:

- **Correct:** every run is marked correct for the accuracy figure.
- **Partly right:** the answer stands, and L2's extra steps become the workaround users see.
- **Wrong:** pick the right category and type the corrected steps. Every run is marked wrong with that category, the known issue's category changes, and the steps become the workaround.
- **Save as the answer for this error** (on by default): the answer, or L2's corrected one, becomes the approved answer for the group's error signature(s), so new runs get it straight away with no AI call.

Runs that join the known issue later take the same verdict. A run L2 already reviewed on its own keeps that review, unless L2 changes the group check. Known issues whose L1 answer isn't checked yet appear under **Known issues to decide** in L2 Review, and the known issues list has an **L1 answer** column.

### When every affected user reran OK

Genie Pulse follows each known issue per user and task: did the user's latest rerun after the failure pass? (Replays never count; uploaded test reruns do, in DEV/UAT.) When **every** pair has passed:

- **Proposed issue, no Jira ticket yet** → status **Resolved by L1 resolution – L2 to close**, and one team email. On the known issue page L2 chooses:
  - **Close – no ticket needed:** the issue is resolved, its open runs are closed, and the L1 answer is marked correct (unless L2 already checked it).
  - **Raise Jira for the record:** one ticket in the standard layout plus a counts-only rerun comment; the status becomes **All reruns passed – move to Done**. When L2 moves the ticket to Done the issue resolves, with no user emails.
- **Confirmed issue with an open ticket (not In Testing)** → **All reruns passed – move to Done**, one counts-only Jira comment and one team email. Genie Pulse never changes the ticket status.
- **The same error comes back before L2 closes it:** the issue returns to its previous status and the team gets a short email.

These issues appear under **Known issues to decide** in L2 Review with an **All reruns OK** badge. Users are not emailed – they have already rerun successfully.

### Single incidents (not in a known issue): rerun OK after the L1 resolution

When the user's rerun passes after the L1 resolution, Prod Support gets **one** green email per incident ("INC-45 – rerun OK after the L1 resolution"):
- **No ticket:** no action needed. If L2 still wants a Jira ticket (e.g. a repeat problem the bot should handle itself), use **Raise Jira ticket (L2)** on the incident page; the incident stays resolved.
- **Jira ticket open:** one counts-only Jira comment and the email asks L2 to move it to Done. When it reaches Done the incident is resolved and the user is not emailed again.

A user's ticket request makes the incident a one-run known issue, so it follows the known-issue flow above; its pending request is marked **not needed – the rerun after the L1 resolution passed**.

In DEV and UAT, email subjects start with `[TEST] [ENV]` and the email header reads **[TEST] Genie Pulse**. PROD (and the pilot, which runs on the PROD settings) has neither.


## Data warnings – input problems the bot carried on with

The Genie team tags input problems that do not stop the run as `[WARNING] [DATA] <what is wrong>: <count>`,
e.g. `[WARNING] [DATA] Duplicate ISINs present: 3`.

| Log line | Meaning | What Genie Pulse does |
|---|---|---|
| `[ERROR]` / `[FATAL]` | The user is blocked | Incident with the L1 resolution |
| `[WARNING] [DATA] …` | Input problem, bot continued | **Data warning** – console only: no incident, no ticket, no email |
| `[WARNING]` (untagged) | Code issue, bot continued | Code finding for developers |

* Older logs without the tag: a `[WARNING]` line containing one of the keywords L2 keeps on
  **Incidents → Data warnings** (e.g. "duplicate isin") counts as a data warning.
* A run that finishes with data warnings shows under **Fetch logs** as "N data" next to *No error*.
* If the run later fails, the incident shows **"Likely caused by input data"** with the warnings, and the user's
  message asks them to check the input first.
* L2 can write guidance per warning type ("remove the duplicate ISINs and rerun"); it becomes an approved
  knowledge-base answer. Data warnings never get a Jira ticket – they are the user's input, not the bot's code.
* ISINs and other identifiers are masked; only counts and the warning type are kept.

## Business-friendly L1 resolution

Bot users work in Business Ops, not IT, so every message they get has four parts:

| Part | Example |
| --- | --- |
| What happened | "Excel was open, so the bot could not read the input file." |
| Whose problem | "Something on your PC needs a quick fix." (set by the category) |
| What to do | Up to 3 short steps, each starting with an action |
| What happens next | "Rerun the task. If it fails again, you can raise a ticket from this window." |

The status document carries these as `user_view`; the incident page shows them as "As the user sees it".

**Free plain-language check (no AI).** Flags technical words (exception, API, HTTP, server, timeout, VPN, cache…) with a
plain alternative, code-like text (class names, error numbers, file paths), sentences over 20 words and more than 3 steps.
Application names users know (ICON, Excel, Fidessa…) are allowed. L2 edits both lists in **Runbooks → User wording**.

| Where the answer came from | What the user gets |
| --- | --- |
| Known-error rule, outage message | L2's own text. If it fails the check, L2 sees a note to reword it in Runbooks |
| AI, reused AI answer, approved answer | Its wording if plain; otherwise the plain text of the error type. The AI's wording is kept for L2 |
| Knowledge base (past Jira fix) | L2's "What to tell the user" if set, else "This problem has been solved before" + the error type's plain text. The Jira fix is L2-only |
| Known issue | Fixed plain message + L2's "Workaround for the user". "Technical notes for L2" are never shown |

User emails apply the same check: a ticket title, workaround or Jira fix text that fails it is left out, and "L2" is
written as "Genie support".

**Make it business-friendly (AI).** A button on the rules, knowledge article and known-issue editors. It runs only on
click, shows the token estimate first, sends masked text, and its result is checked before L2 saves it.

Built-in rule texts were reworded. Rules L2 never edited take the new wording once at startup; edited rules are left alone.

### Users are never asked to report or send details

Genie Pulse already has the log, the error, the last step and the run details, and Genie support sees every incident
in My Work. So no user message asks the user to report the problem, contact support, raise a ticket, or send logs,
screenshots, input or steps.

- The AI is told this in its instructions. Steps it still writes that ask for it are **removed automatically**; the
  incident shows L2 "N step(s) removed – they asked the user to report the problem or send details".
- The plain-language check flags the same phrases in rules, KB texts and known-issue workarounds as you type
  (Runbooks → User wording lists any saved text that fails).
- **Bot fault (BOT_DEFECT) and cause not found (UNKNOWN):** the steps follow the real ticket state (Dec 2026).
  The window never says "Genie support has been told" or "you will get an email" before there is a ticket the user
  is on:

  | Situation | Step 1 | What happens next |
  |---|---|---|
  | No ticket yet | "Click Raise ticket so Genie support fixes the bot (finds the cause) and emails you when it is done" | "Genie support can see this failure, but a ticket is what gets it fixed (looked into)…" |
  | Overnight run (ticket raised automatically), or the user has asked | "Nothing to do – a ticket has been raised for Genie support" | "You will get an email when it is fixed." |
  | Ticket raised and the user is on it | "Nothing to do – Genie support has your ticket GIAT-n" | same |
  | Ticket already raised by someone else | "Click Add me to GIAT-n – that is all you need to do" | "Genie support is already working on GIAT-n. Once you are added…" |

  Bot faults also get "Don't run this task again until you get the email saying it is fixed". L2's own workaround
  steps (known issues) are kept; only the default steps are replaced.
- **Declared or detected outage:** "Nothing to do – Genie support already knows this system is down" and "Don't run
  this task again until you get the email saying the system is back" (unless the system has its own steps).
- **User-side problems** (file open, input data, system slow): "…If it fails again, you can raise a ticket from this
  window." Nobody is told automatically without a ticket.
- Built-in rules L2 never edited take the new steps once at startup; rules L2 changed are left alone. Messages users
  already received are not changed.

## Users Affected in Jira: split by bot and task

For a known issue ticket, **Users Affected** is a table with one row per bot and task (busiest first) and a **Total** row:

| Bot | Task | Users | Employee numbers | Failed runs | First seen | Last seen |
|---|---|---|---|---|---|---|
| IM | MF Task | 3 | 90000001, 90000002, 90000003 | 3 | … | … |
| IM | DMDS Bond Set-up | 2 | 90000001, 90000004 | 2 | … | … |
| **Total** | **2 tasks** | **4** | | **5** | … | … |

- **Only users on the ticket are listed** (Dec 2026): users who clicked **Raise ticket** or **Add me** in GenieGuard, and users whose run was overnight (nobody could click; marked "(overnight run)"). Everyone else who hit the problem is one counts line: "Also hit this problem without asking to be added: N user(s), N run(s) – see KI-n in Genie Pulse." A ticket Genie Pulse raised by itself lists nobody until someone asks.
- Up to 40 employee numbers per row, then "+N more"; names and e-mail addresses stay in the console.
- **Add me** lists the user straight away and tells the team: one "user(s) added to GIAT-n" e-mail per ticket, combining every Add me within 10 minutes, each user once per ticket (incident numbers and counts only).
- **Add me when the fix is already out** (In Testing / Done): the user is not added; GenieGuard answers "A fix is ready – run the task again".
- **Only listed users get the ticket's e-mails** (in progress, In Testing, fixed – please rerun, reminders, still not fixed). Everyone else sees the news in GenieGuard at their next run.
- **L2 takes a run out of the group**: it leaves Users Affected at the next refresh and the ticket gets a comment naming the INC number only.
- A user who failed in two tasks is counted in each task row but once in the total; a note under the table says so.
- The table is refreshed with the rest of the description (at most every 15 minutes per ticket).
- Open tickets created before Dec 2026 are rewritten once to this layout (`jira_users_asked_only_v2`), with one comment explaining the change; closed tickets are not touched.
- The "new ticket" email to the team lists the tasks with their user and run counts.

## Known issues group themselves (Dec 2026)

No L2 confirmation any more: runs with the same rule or error are one known issue at once (also across tasks, and across
bots when the error is in shared Genie code). The first *Raise ticket* creates the one Jira ticket; other users see
“being raised”, then “Ticket already raised – KEY” with *Add me*. Details and confidence levels: `KNOWN_ISSUES.md`.

## Reruns while a ticket is open (Dec 2026)

GenieGuard checks per bot **and task** and never blocks a run: a task with an open ticket shows a notice only.

| What happens | Genie Pulse |
|---|---|
| Same error again, user already on the ticket | Joins the same known issue/ticket (one more occurrence). GenieGuard says "already raised – you are already on it"; no ticket button, no e-mail. |
| Same error, another user | "Ticket already raised – GIAT-n" with **Add me** (unchanged). |
| The task runs OK while the ticket is open and no fix was released | The user is **recovered**: incident `RESOLVED` with reason *Worked on rerun – no fix released* (never proof of an answer). Jira Users Affected marks the user "(recovered)"; the ticket stays open. The GenieGuard window shows it – no e-mail. |
| Every affected user recovered and no new failure for **2 business days** | L2 gets one e-mail "Looks intermittent – GIAT-n" and the known issue shows **Close as intermittent** (adds a Jira comment; L2 moves the ticket to Done) or **Keep open** (asked again only if it fails again and everyone recovers again). Single-incident tickets get the same e-mail. Genie Pulse never changes the ticket status. |
| 3 or more recoveries on one known issue | The known issue suggests the workaround "Run the task once more – this problem often clears on a second run." L2 clicks **Add as workaround for users**; the next users see it first. |
| A fix was released (In Testing / Done) | Unchanged: a clean run proves L2's fix; a failure counts against it. |

## One pending incident per user and task (Dec 2026)

- **The next run of a task settles every older pending incident of that user and task** (Diagnosed / Waiting for rerun), not only the latest:
  - works → the latest is "rerun worked" (or "ran cleanly" in DEV / shadow); older ones are closed **Superseded – a later run of the task worked (#n)**;
  - same error → the latest is "rerun failed"; older ones are **Superseded (#n)**;
  - different error → all older ones are **Superseded – the task ran again (#n)**.
- Superseded never counts as proof of an answer and never feeds AI learning. The incident page links "superseded by #n".
- Incidents on an open L2 ticket or known issue are left to the ticket flow.
- **Rerun window: 2 days** for every incident (a released fix restarts the clock). After that the incident has closed itself ("No rerun within 2 days") and the next run is a new run. Only a known issue whose fix is In Testing keeps waiting.
- **GenieGuard checks with Genie Pulse**: `incidents/users/<employee no.>/open.json` lists each user's open incident per bot + task (FR-23). It is refreshed by the background worker (about every minute, only when something changed). GenieGuard shows it before the task starts – "Your last run of … failed. This run will count as your rerun." – and never blocks.
- **Startup clean-up**: existing users + tasks with several pending incidents keep only the latest; the rest are superseded and audited.


## One bot per known issue, tasks in the ticket, Correlation (Dec 2026)

- **A known issue and its one Jira ticket are for one bot**, across any of its tasks. The same problem in another
  bot gets its own known issue and ticket – never merged. Known issues grouped across bots before this change are
  listed at the top of Incidents → Correlation so L2 can use *Remove from group*.
- **Ticket summary follows the tasks.** "IM - Asset Addition - File in use" while one task's users are on the
  ticket; once a user of a second task raises or clicks Add me it becomes "IM - File in use" and Users Affected
  starts with "Tasks affected (2): …". One Jira comment says so. A summary L2 rewrote in Jira is left alone.
- **Log File Path(s) lists only runs of users on the ticket** (Raise ticket / Add me / overnight), like Users
  Affected. Other runs are counted only. Open tickets were refreshed once.
- **Incidents → Correlation** (read-only for viewers, counts only): the same error in many bots/tasks, a bot × task
  heat map, shared Genie code hot spots, bursts of external failures not in a declared outage, the timeline of the
  related known issues, and suggested links between known issues of different bots. L2 marks a pair *Same root
  cause* or *Not related*; this is a console note only (listed on both known issue pages) – nothing goes to Jira.
- **Before the first console sign-in** (Genie Auth PSID = signed-in user) the service makes no outside calls: the
  S3 poller, the Jira/e-mail worker and the S3/Jira/e-mail/AI health checks wait, so the log has no sign-in errors.

## Time zones (Dec 2026)

- **Stored in UTC, always sent with the zone.** The local database used to drop the zone, so the console read UTC
  times as local time (a run from a few minutes ago showed "6 h ago" in India). Every time now leaves the API as UTC.
- **Top bar switch, next to the theme:** Auto (this PC), India (IST), UK (London), US Eastern, US Central, Hong Kong,
  Singapore, UTC. Saved per person in the browser. Every time in the console follows it, with the zone shown
  (`22 Dec 15:05 IST`). Hovering a time shows the same moment in IST, London, New York, Hong Kong and UTC.
  "Per day" charts count days in the chosen zone.
- **Team zone (default India):** Jira tickets and team e-mails show `22 Dec 2026 15:05 IST (09:35 UTC)`.
  SLA business days are Monday–Friday in India time; a ticket raised Friday evening IST is due Monday.
  Manager setting: Admin → Platform settings → Time zones (database, no .env change).
- **The user's own PC time** is on the incident page ("on the user's PC: 22 Dec 10:35 (UTC+00:00)"), from:
  1. GenieGuard (`utc_offset` / `tz` in `meta.json`, FR-24 – optional);
  2. else the last log line's time compared with the S3 upload time (only real zone offsets, within 5 minutes);
  3. else the bot's default zone (Admin → Platform settings → Time zones).
- Log lines keep the times the PC wrote.

## Long runs – busy, silent, not an error (Dec 2026)

Large inputs can keep a bot busy for 1–2 hours with the same last log line. The window then says *Not Responding*
(the work runs on the UI thread), and users often think it is stuck. GenieGuard checks the CPU of the bot **and the
programs it started** (Excel, the ICON client): silent but busy is a **long run** – never stopped; silent and idle for
30 minutes is a hang.

- **Record, not incident.** A long run is an **LR-n** record under **Incidents → Long runs** (L2 and managers only).
  It is not an error: no answer, no ticket, no user e-mail, and it does not count in failure figures.
- **Updated regularly.** GenieGuard rewrites `incidents/watch/<run_id>.json` every 5 minutes; each report adds a point
  to the record's timeline: running for, log silent for, busy or quiet, last step, progress (when the bot logs
  `Processed N / total`), processes watched.
- **Ends one of four ways:**
  - **Finished** – the final report after a clean end.
  - **Ended in an error** – the failure is uploaded with the **same run ID**; the normal incident (L1 answer, ticket,
    rerun …) is created as before, and it links to the long run, whose history shows on the incident page.
  - **Quiet** – busy has stopped but the log is still silent; after 30 minutes GenieGuard treats it as a hang and
    uploads it (same run ID, so it also links).
  - **Lost contact** – no report for 15 minutes beyond the report period (PC off or user logged off).
- **What L2 tells a user who calls:** the LR-n page starts with a sentence to read out, e.g. "It is working – leave it
  running. Busy for 1 h 26 min … 18,000 / 20,000". Search by employee number, bot, task or LR-n.
- **Team e-mails (no user IDs), once per run each:** passed the hard limit (3 h), gone quiet, lost contact.
- **Limits** (**Long runs → Limits & usual times**, managers): long run after 15 min silent while busy, hung after
  30 min silent and idle, report every 5 min, hard limit 180 min, lost after 15 min – plus overrides per bot task.
  They are published to GenieGuard in `status/dependencies.json`, so no GenieGuard release is needed. The tab also
  shows each task's usual and longest time from finished long runs.
