# Genie Pulse – operations console

Genie Pulse is the new name of the console (subtitle: AI L1 Production Support). Nothing in `connectors/`, `config.py` or the env files changed.

## Menu – three workspaces

| Workspace | Section | What it shows | Who |
|---|---|---|---|
| Work | Command Centre | KPIs with change vs the previous period (24 h / 7 d / 30 d), live pipeline, incident trend, failure categories, automation opportunities, Genie Assistant (rule-based *Recommend*; *Ask Genie* calls the AI only on click, cost shown first), Genie Pulse stages, service health, ticket & SLA summary, recent learnings | everyone (Ask Genie: L2+) |
| | My Work | **Inbox**: every item waiting for L2 in one list, most urgent first, one main action per card; *Assign to me* / take over (changes nothing in Jira). Answers to check, sent e-mails | L2 |
| | Incidents | All incidents (five stages: New, Needs L2, With user, With L2 ticket, Closed); Grouped by known issue; Correlation | everyone |
| | Run monitor | Every bot run GenieGuard reports (start, every 5 minutes, end): **Overview** (runs per day, what ran when, how long each task takes, weekday × hour, where it fails; click to open those runs), **Live** (incl. "Waiting for the user", "rerun of #n") (running now, "longer than usual"), **Bots & tasks** (runs, results, success %, usual and longest time; per user for L2), **Users**, **History** (90 days), **Long runs** (busy runs with a silent log, LR-n). Users never see it | Bots & tasks: everyone (counts only); the rest: L2 and managers |
| | Tickets & Follow-up | Tickets & SLA (pick-up within 2 h, closed/updated within 1 business day); Waiting for reruns; Access requests | L2 |
| Teach Genie | Knowledge | Review (three buckets), Published (with Try a question), Import & settings – see KNOWLEDGE_BASE.md | L2 / manager |
| | Runbooks | Known errors (one card per error – the exception glossary is part of them), systems & outages, user wording | L2 |
| | Findings | Code findings, data warnings | L2 |
| Run the service | Intake & Pipeline | Fetch logs, try a log, bots & tasks | L2 |
| | System Health | Overview, service components, connections | everyone |
| | Insights | Outcomes, cost per day, AI usage, audit log, AI call record | L2 / manager |
| | Admin | Integrations, e-mails, users, database, platform settings, pilot control | manager |

Old links (`/requests`, `/my-work`, `/insights`, `/findings`, `/pilot`, `/automation/...`) redirect to the new pages.

**Helpers on every page:** Ctrl+K (or ⌘K) opens quick search – type `#123`, `KI-4` or a page name. The **?** button explains the current page, the five stages and the terms used. The sun/moon button switches light/dark; the user menu also offers *Follow Windows*.

**Remove a run from a known-issue group (L2):** on the known issue's incident table, *Remove from group* asks for a reason (audit log) and either handles the run on its own (it appears in My Work as "check the answer") or moves it to another open known issue of the same bot. A removed run is never grouped back into that issue; the old ticket's Users Affected is refreshed on the next Jira sync.

## Known errors (Runbooks)
One card per error, in four parts:
1. **When the log shows** – the exception type (pick one that was seen in your logs, with its count, or a common .NET one) and, optionally, words from the message. Regex is under *Advanced*.
2. **What it means** – one line for L2 and the AI (this is what the old exception glossary held).
3. **What happens** – *Tell the user what to do* (plain steps; for a fault in the bot, that Genie support is told) · *The user needs access – offer "Request access"* · *Let the AI answer, using the meaning* · *Expected by the developers – treat as a warning*.
4. **What L2 does** – notes, never shown to users.

Glossary entries were turned into "Let the AI answer" cards once (`EXPLAIN_<type>`), and the glossary tab is gone (`/intake/glossary` opens Known errors). Below the list: **Seen in logs but not explained** (error types from real failures in the last 90 days that no card names – *Create card*) and **Not needed in 90 days** (cards that answered nothing). On a card, *Draft this card with AI* fills the form from masked examples of that error (cost shown first; nothing is saved until Save). Built-in cards `GENIE_BOT_ACCESS` and `GENIE_TASK_ACCESS` cover the Genie wrapper refusing a bot or task download.

## Genie wrapper logs
The wrapper writes one log per bot launch (`C:\GenieWrapper_<ENV>\<bot>_<date time>.txt` on the PC) and uploads it to the log bucket under `Wrapper_logs/<bot>/<year>/<month>/` – the same layout as bot logs, without a task folder. It is the only place a refused bot download, an unreachable Genie server or a failed copy shows up.
- **Two ways in:** GenieGuard watches the PC folder and uploads a wrapper failure at once (FR-33); Genie Pulse also reads `Wrapper_logs/` (Fetch logs → *Genie wrapper logs*, and the poller where logs are processed automatically). A launch GenieGuard already reported is not counted twice.
- **Picking files:** the file names are not reliable, so files are picked by their S3 *last updated* time, newest first, and the user is read from the log (`Logged in user : …`). A file uploaded again with more lines is read again for the new lines only.
- **What becomes an incident:** only a log with an `[ERROR]`. It shows as *IM · Genie wrapper* (no task) with failure type `WRAPPER`, and is triaged by the known-error cards as usual – a refused bot download offers **Request access**.
- **Folder:** default `Wrapper_logs/`; managers can change it on Fetch logs. The simulator's are in `Wrapper_logs_SIM/` (DEV/UAT).

## Request access
When a card says the user needs access, GenieGuard shows **Request access** instead of *Raise ticket*.
- The request goes to the Genie team's Jira as its own small ticket: employee number, bot, task, the access needed and the date – never logs, names or emails. It goes to the same Jira project, issue type and epic as incident tickets; only the label differs (`GENIE-ACCESS`, changeable under **Tickets & Follow-up → Access requests**, managers).
- One open request per user + bot + task: asking again shows *Access already requested – KEY*.
- The team gets an email for each new request; L2 sees them all under **Access requests**.
- Jira **Done** → the user is emailed *Access granted – you can run … now*; resolution *Won't Do / Declined / Rejected* → *declined*.
- Missing access is never a bot failure: it never forms a known issue, never asks for a rerun, and access tickets are never imported into the knowledge base.

## Database – delete several rows (Admin → Database, DEV/UAT)
Tick rows, or *Delete all N matching* the current filter. The preview shows how many rows go and which linked rows go with them (*also delete linked rows* is on by default). A CSV copy is downloaded first, a reason is required and the table name must be typed to confirm. One transaction, at most 5,000 rows, written to the audit log with the keys. PROD and pilot are view-only; the audit log can never be deleted. *Quick clean-ups*: test users' runs (452xxxx), AI calls and notifications older than 30 days.

## Health checks
Every 5 minutes, from the background worker: S3 (listing an empty prefix), AI-platform sign-in (cached token), Jira profile,
Exchange sign-in, Genie Auth passkeys, SSO (from recent sign-ins). **GPT and embeddings are never called to check them** – they
are judged from real calls in the last 24 hours. Samples are kept 48 hours (24-hour uptime figure).

## AI call record
Every AI call stores the masked prompt (after the leak check), the system-prompt version and the answer, with tokens, cost and
time. Kept 90 days, then deleted by the worker. Managers only; opening a call is written to the audit log.

## Prompt-injection screen
Before the AI is asked, the masked error text and breadcrumbs are checked for instructions aimed at the AI ("ignore previous
instructions", "reveal your system prompt", role changes…). On a hit the AI is not asked and the incident goes to L2.

## Ticket SLA
- Picked up = Jira assignee set, or status moved off "To do". Target 2 hours.
- Updated = a status change in Jira (the service never changes status) or Done. Target 1 business day (Mon–Fri, UTC, no holidays).
- "At risk" from 75 % of the time. Targets are stored in the database and changed by managers on the Tickets & SLA page.
- Times are taken at the Jira sync, so up to one sync interval (5 min) late. Tickets created before this release have no pick-up
  time until the next sync sees them assigned.
