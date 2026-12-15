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
