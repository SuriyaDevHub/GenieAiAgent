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
