# Genie Pulse – operations console

Genie Pulse is the new name of the console (subtitle: AI L1 Production Support). Nothing in `connectors/`, `config.py` or the env files changed.

## Menu – three workspaces

| Workspace | Section | What it shows | Who |
|---|---|---|---|
| Operations | Command Centre | Health banner, KPIs (logs read, failures, answered automatically, awaiting L2, awaiting rerun, escalations, outages, SLA, AI cost), who answered today's failures, open work, safety counts | everyone (logs/cost: L2+) |
| | Intake & Pipeline | Fetch logs, try a log, bots & tasks | L2 |
| | System Health | Overview, service components (poller, worker, masker, triage, knowledge index, e-mail), connections – checked every 5 min | everyone |
| Incident Intelligence | Incidents | Incidents with decision path, journey timeline and recommended next action | everyone |
| | L2 Review | Needs review, AI suggestions, notifications | L2 |
| | Tickets, SLA & Reruns | SLA board (pick-up within 2 h, closed/updated within 1 business day); reruns we wait for, results, write-step blocks | L2 (targets: manager) |
| | Knowledge Index | As before | |
| | Runbooks | Known-error rules, exception glossary, Systems & outages | L2 (outages: everyone) |
| Platform | Metrics & Cost | Outcomes, cost per day, AI usage | everyone / L2 |
| | Audit & Logs | Audit log; AI call record (managers, every view audited) | L2 / manager |
| | Admin | Integrations, e-mails, users, database, platform settings (read-only), pilot control | L2 / manager |

Old addresses redirect to the new pages.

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
