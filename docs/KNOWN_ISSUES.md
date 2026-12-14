# Known issues – one ticket per root cause

When several runs fail for the same reason (same user or different users, same task or different tasks of one
bot), Genie AI groups them into one **known issue**. A known issue gets **one** Jira ticket. Every user who hits it
afterwards gets the normal L1 answer **plus** "This is a known issue (GEN-123). Genie L2 support is already working on
it – you do not need to raise a ticket."

Console: **Incidents → Known issues** (everyone can view; L2 / admin role acts).

## 1. How runs are grouped

| Match | When two runs count as the same issue |
|---|---|
| **Rule** | Both matched the same known-error rule (e.g. `FILE_LOCKED`) for the same bot |
| **Error** | Same bot, same exception type and same cleaned-up message. The task is **not** part of the key, so the same defect in *DMDS Bond Set-up* and *MF Task* is one issue |
| **Similar** | AI-diagnosed errors whose masked error text is ≥ 0.92 similar (`GENIE_KNOWN_ISSUE_SIMILARITY`) |

Different bots are never grouped together.

## 2. When a known issue is proposed

| Category | Proposed to L2 when … |
|---|---|
| Bot defect, unknown, dependency | the same issue is seen in **2 runs** (`GENIE_KNOWN_ISSUE_DEFECT_MIN_RUNS`), or a user clicks *Raise ticket* |
| User's PC, access, input data | **3 users** or **5 runs** within **7 days** (`…USER_SIDE_MIN_USERS / _MIN_RUNS / WINDOW_DAYS`) – one user's own PC problem is not a bot issue, but many users with the same "user-side" error means the bot should handle it |

A proposed issue changes nothing for users yet. During the POC **L2 confirms** every known issue.

## 3. What L2 does (Known issues → KI-n)

1. **Confirm** – either *Raise one Jira ticket now* (needs `GENIE_JIRA_ENABLED=true`) or *link an existing ticket*
   key. Optionally write a **workaround** for users (masked before saving).
   - Every open ticket request in the group is linked to that one ticket (no duplicates).
   - All affected users are emailed the ticket key once (shadow mode / UAT: no user emails, as everywhere).
2. **Dismiss** – the runs are not one problem.
3. **Remove** an incident that has a different cause (incident page or known-issue page).
4. **Merge** two known issues of the same bot.
5. **Mark resolved** – normally automatic when the Jira ticket is resolved. Affected users are emailed "fixed, please
   rerun".

**Group existing incidents** groups incidents recorded before this feature (or after a reset). Safe to click again.

## 4. What users get

For a confirmed issue, the GenieGuard answer (and the email) contains:

- the usual L1 diagnosis and steps, with L2's workaround as the **first** step;
- "This is a known issue (KEY). Genie L2 support is already working on it – you do not need to raise a ticket.";
- the ticket button changes from *Raise ticket* to *Add me to GEN-123*, which only records the user on the known issue;
  no new Jira ticket is created.

## 5. What Jira gets

- One ticket per known issue: summary `[Genie] IM: <title> (known issue – N runs, M users)`, label `genie-ki-<id>`,
  under the configured epic, with one example run (real business IDs of the failed items only, D-16).
- New occurrences are **not** one comment each. Every 24 h (`GENIE_KNOWN_ISSUE_DIGEST_HOURS`) one summary comment:
  "N new runs, M users, tasks …". Counts only – never user names or employee numbers.
- In the console, L2 (admin) and managers see the **user ID** (employee number) of each incident and an
  "Affected users" list on the known issue; clicking an ID lists all incidents of that user. Viewers see
  "User 1, User 2…" / "hidden". User IDs never go to Jira or the AI.

## 6. When it comes back

If a resolved issue is seen again within 30 days (`GENIE_KNOWN_ISSUE_REGRESSION_DAYS`), it reopens as **regression**,
stays on the same ticket, and Prod Support is alerted. No new ticket is created.
