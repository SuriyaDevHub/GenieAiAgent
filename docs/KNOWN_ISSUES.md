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

## 6. When the Jira ticket is closed

The service checks Jira every few minutes (**Check Jira now** on the known issue does it at once).

| Jira resolution | What happens |
|---|---|
| Fixed / Done (or none) | Known issue → **Fixed – waiting for reruns**. Every open incident in the group → *Waiting for rerun*. Each affected user gets **one** email: the ticket's **Resolution description** (masked), then "fixed – please run the task again", with their tasks listed. |
| Won't Do, Duplicate, Cannot Reproduce … | Known issue → **Closed in Jira – not fixed**. Users are **not** told it is fixed; Prod Support is alerted to decide. |

Each user's next run of the task is the check: success → incident *Resolved*; same error → *Advice did not fix it*;
no run within 2 days → *Closed – no rerun*. When nobody is waiting any more the known issue becomes
**Resolved – fix checked** and one counts-only comment goes on the ticket ("3 successful reruns, 0 failed, 1 did not
rerun").

If the ticket is moved out of Done in Jira within 14 days, the known issue is open again (no user emails).

## 7. When it comes back

If the same error is seen after the fix (within 30 days, `GENIE_KNOWN_ISSUE_REGRESSION_DAYS`), the known issue becomes
**Came back – L2 to decide** and Prod Support is alerted. Users are **not** told "known issue" until L2 chooses, on
the known issue page:

- **Reopen GEN-n** – the same ticket is followed again and gets a comment. If your `connectors/jira.py` has an optional
  `reopen(key)` method it is also moved out of Done; otherwise L2 moves it in Jira.
- **Raise new linked ticket** (or enter a key raised by hand) – the new ticket's summary and description name the
  earlier one (label `genie-regression-of-<key>`), the earlier ticket gets a "followed up in …" comment, and an
  optional `link(new_key, old_key)` connector method adds a Jira issue link. Earlier tickets are listed on the page.

Either way the issue is *Confirmed* again and the users who failed since the fix are told the (new) ticket key.
