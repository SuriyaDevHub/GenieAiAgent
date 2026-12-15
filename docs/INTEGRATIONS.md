# Jira and email notifications (W5)

How the AI Support Service raises Genie L2 tickets in Jira (gojira) and keeps users and Prod Support informed by
email through Microsoft 365. Setup is in the web console under **Admin → Integrations**; every email is listed
under **Operations → Notifications**.

## 1. What happens when

| Event | Jira | Email to | Notes |
|---|---|---|---|
| User submits the pre-filled ticket in GenieGuard (or an unattended run fails with an unknown / bot-defect error) | Ticket created in the Genie L2 project. In `approve` mode it waits for L2 to click **Create in Jira** | User: "ticket GEN-123 raised" + SLA text · Prod Support: "new ticket" | |
| Same bot + same error signature while a ticket is still open | Comment "another occurrence" on the open ticket, **no new ticket** | User: "known issue GEN-123 – your report was added" | Within 30 days (`GENIE_JIRA_DUPLICATE_DAYS`) |
| L2 assigns the ticket (status sync every 5 min) | – | Each affected user: "Genie support is working on GEN-123" | Answers "how do I know L2 will look at it?" |
| Ticket resolved in Jira | Incident state → *Ticket resolved – waiting for rerun* | Each affected user: "GEN-123 resolved – please rerun" | The rerun outcome then closes the loop (W4 fix check) |
| Unattended run fails | – | User **and** Prod Support: what happened, rerun status, ticket | Decision D-15 |
| Outage opened (detected or declared) | – | Prod Support + owner team, **once per outage** | `owner_email` in `dependencies.yaml` |
| Outage marked recovered | – | Each affected user: "system is back – run the task again" · Prod Support + owner | |
| L2 records a ticket raised by hand | Tracked like a created one (sync + duplicates) | User: "ticket raised" | When Jira integration is off |

Each user gets their own email (addresses are never shared between users). Every email has a fixed dedupe key,
so retries and repeated detections never send the same message twice.

## 2. What goes into the Jira ticket

Summary `[Genie] <bot>: <title>` (masked). Description: bot and version, mode, run id, the reporting user's
employee number (stands in for the Jira reporter field until users have Jira accounts – G8), AI service diagnosis
(category, source, rule), error type and message, last step and write-step flag, advice already given, rerun
result, the user's comments, the log excerpt, a link to the console incident and the S3 key of the full log.
Labels: `genie-ai`, `genie-run-<run id>`, `genie-bot-<bot>`, `genie-sig-<signature>` (duplicate tracking and
retry-safe creation).

**What is real and what is masked (decision D-16).** The failed items' business identifiers – ISIN, SEDOL,
CUSIP, trade id, account (`GENIE_JIRA_UNMASK_TYPES`) – appear with their **real** values; emails, logins, hosts,
machine names, file names and all other personal data stay **masked**. The service does not store real values:
when it creates the ticket it re-reads the raw log from S3, masks it again to rebuild the placeholder map in
memory, swaps back only the allowed types, and discards the map. The user's comments follow the same rule. If the
raw log cannot be read, the ticket is still raised with everything masked and says so. None of this is ever sent
to the AI platform.

`GENIE_JIRA_ATTACH_RAW_LOG=true` attaches the whole unmasked log. That goes beyond D-16 (it exposes all personal
data in the log to everyone who can open the ticket), so keep it off unless InfoSec approves it.

If Jira is down, creation is retried every 15 s up to 5 times, then the request shows as *Jira failed* in the
**Tickets to raise** queue with a **Retry** button. A retry first searches for the run label, so a ticket whose
response was lost is never created twice.

## 3. Setup checklist

### Jira (gojira)
1. Service account with **create issue, add comment, browse** on the Genie L2 project (UAT: the test project).
2. Personal access token for it → `GENIE_JIRA_PAT` in the Windows service environment (never in `.env` or Git).
3. Set `GENIE_JIRA_BASE_URL`, `GENIE_JIRA_PROJECT_KEY`, `GENIE_JIRA_ISSUE_TYPE`, then **Test Jira connection**.
4. Optional: `GENIE_JIRA_PRIORITY_URGENT`, `GENIE_JIRA_COMPONENTS`.

### Email (shared Outlook mailbox over EWS)
1. The shared mailbox and service account the Genie bots already use for `SendMail`.
2. `GENIE_EWS_ENDPOINT` (blank = autodiscover), `GENIE_EWS_MAILBOX`, `GENIE_EWS_DOMAIN`; username and password from
   Genie Auth passkeys (`ews_username`, `ews_password`).
3. `GENIE_NOTIFY_PROVIDER=log` first: emails appear in **Notifications** with a preview but are not sent. Switch to
   `ews` once the content is approved. Microsoft Graph is no longer supported.

### Who receives mail in each environment

| Environment | Genie team (`GENIE_PROD_SUPPORT_EMAIL` + CC) | Bot users and system owners |
|---|---|---|
| DEV | always | never – kept as **Preview only** in Notifications |
| UAT | always | only `GENIE_UAT_TEST_USERS` (employee numbers and/or e-mails); others: preview |
| Pilot / PROD | always | the real users; preview only while shadow mode is on or user e-mails are switched off |

No e-mail is ever re-addressed to someone else. UAT with real email refuses to start without `GENIE_UAT_TEST_USERS`.
Subjects outside PROD are prefixed `[DEV]` / `[UAT]`. The old `GENIE_NOTIFY_ALLOWLIST` is still read as the tester list
(with a warning); `GENIE_NOTIFY_REDIRECT_TO` is no longer used.

### Employee number → email
* `static` (POC): a YAML file outside Git, `<employee no>: {email: ..., name: ...}`, for the 10 pilot users.
* Console users: the `mail` value of the sign-in token is stored at login and always wins.
* `ews`: bot users (who never sign in) are looked up in the Exchange directory with the shared mailbox account.
  Exactly one match is required – the service never guesses a recipient. Results are cached for 24 h.

## 4. Open questions

| # | Question | Default until answered |
|---|---|---|
| G8 | Do business users have Jira accounts (reporter / watcher)? | No – users are updated by email |
| G9 | First-response time to promise users | "within 1 business day" (`GENIE_TICKET_SLA_TEXT`) |
| G10 | Jira webhooks to the server, or polling? | Polling every 5 min |
| W5-1 | Who can create the Entra app and the application access policy? | – (blocks real email) |
| W5-2 | Jira issue type, priority names and component for Genie L2 | `Bug`, no priority, no component |
| W5-3 | May the unmasked log be attached to Jira tickets? | No |
| W5-4 | Owner-team mailboxes for ICON and the APIs (for outage emails) | Prod Support only |

### Email templates (Dec 2026)
Every email is defined once in `notify/emails.py` (data in → subject + HTML out) and built from Outlook-safe blocks
in `notify/templates.py`: the console's "Genie AI" header in the environment's colour, a status strip (Fixed, Known
issue, Action needed, Regression, Outage…), one heading, numbered steps, an optional warning (e.g. records were already
created – check before rerunning), number tiles for the team, a details table, buttons, and a footer with the reference.
No images, no stylesheets – tables and inline styles only, 600 px wide, readable on a phone.
* **Bot users**: plain language, what to do next; never a Jira or console link (they have neither); "Need help?" line.
* **Genie team**: counts (users, runs, tasks, first seen), diagnosis, **Open in Jira** / **Open in Genie AI console**.
* **Admin → Email templates** shows every email with made-up data (desktop and phone width) and can send any sample
  to your own address to check it in Outlook.
