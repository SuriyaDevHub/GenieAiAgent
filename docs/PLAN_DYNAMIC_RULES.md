# Plan – systems, outages, known-error rules and known issues managed in the console

Status: **plan, not built.** No change to `connectors/`; `config.py` unchanged.

## Today
| What | Where | Who can change it |
|---|---|---|
| Systems the bots depend on (ICON, Pricing API …) + their error patterns | `config/dependencies.yaml` | a developer, then restart |
| Known-error rules (10) | `config/rules.yaml` | a developer, then restart |
| Outages | detected automatically (pattern + several users) or opened by hand | L2 in the console |
| Known issues | grouped automatically by rule id / error key | L2 confirms in the console |

Problems: a new system or rule needs a code change and a restart; L2 cannot say "ICON is down until 3 pm, tell
everyone"; a known issue only catches the **exact** same error key, so a slightly different message becomes a new
incident and goes to the AI (cost) instead of getting the known answer.

## Target: one "Knowledge rules" area in the console, stored in the database

### 1. Systems & outages (replaces dependencies.yaml)
**Systems** (table `systems`): name, owner team + mailbox, which bots/tasks use it, how to recognise it in a log
(simple "contains" phrases; regex as an advanced option), "needs several users before blaming it", status
(Up / Degraded / Down), user message, steps, expected recovery time, active on/off.

**Declare an outage (L2):** Systems & outages → *ICON* → **Mark as down** with a message and ETA
("ICON is down, expected back 15:00 – no need to raise a ticket").
From that moment:
- every incident of a bot/task that uses ICON **and** whose log shows the ICON pattern is answered immediately
  with that message – before rules, KB or AI (0 tokens), and attached to the outage;
- GenieGuard / the task list warning (status file) is updated as today;
- the owner team gets one email; no Jira ticket per user.

**Mark as recovered:** every user who failed during the outage gets "ICON is back – please run the task again";
their reruns are checked as usual.

Automatic detection stays (pattern + several users in a short time → *suspected*, L2 confirms).

### 2. Known-error rules (replaces rules.yaml)
Table `rules`: name, match conditions, applies to (all / bots / tasks), category, user message, steps,
rerun safe, link to a system, order, active, version.

Editing in the console, built for L2 (no regex needed):
- **Match builder:** error type is / ends with · message contains · log contains · failure type · bot / task.
  Regex is an "advanced" field.
- **Test before saving:** paste a log, or run the rule against the last 30 days of incidents → "would match 14
  incidents (12 already answered by AI, 2 by KB)", with the list. A rule that matches nothing, or hundreds, is
  flagged.
- **Create from an incident:** on any incident, *Make a rule from this* pre-fills the conditions from its error and
  the message/steps from the answer L2 approved.
- **History:** every save is a new version (who, when, what changed); one-click roll back; disable instead of delete.
- **Order:** drag to set which rule wins when several match (today: file order).

### 3. Known issues with their own match conditions
Each known issue gets editable **match conditions** (same builder as rules), pre-filled from its incidents:
- *Add condition from this incident* when a slightly different message belongs to the same issue;
- *Test* against recent incidents before saving;
- scope: bot / tasks; optional end date (e.g. stop matching 7 days after the fix is checked).

New incidents are compared with the open known issues' conditions **before** diagnosis: a match gets L2's
workaround + "known issue GIAT-x, L2 is on it" straight away (0 tokens) and is added to the ticket's Users
Affected / Log File Path(s).

### 4. Order in which an incident is answered (after this change)
1. **Active outage** of a system this task uses, pattern found → outage message
2. **Known issue** conditions match → L2 workaround + ticket link
3. **Approved answer** for this exact error
4. **Known-error rule**
5. **KB** (approved past ticket)
6. **AI (+ KB context)**
7. No answer → ticket offer

Each answer records its source ("Answered by", from the earlier plan), so the effect of every rule is visible.

### 5. Moving the YAML in, and keeping UAT / PROD in step
- First start after the update: the YAML files are imported once into the database (nothing is lost); from then on
  the database is the source and the YAML files are only a seed for a brand-new installation.
- **Export / import** (JSON) of systems, rules and known-issue conditions, so rules tested in UAT can be loaded into
  PROD without retyping. Import shows the differences first.

### 6. Safety
- **Bad patterns:** every pattern is compiled and tested on save; length is capped; a pattern that is slow on a test
  log (catastrophic regex) is refused, so one bad rule cannot freeze intake.
- **No personal data in rules:** patterns and messages are checked by the masker on save; a rule containing an
  employee number, email or ISIN is refused (messages go to users and into Jira).
- **Who can change what:** L2 (admin) can edit and declare outages; every change is in the Audit log.
  *Optional:* rule changes need a manager to approve before they go live (see question 1).
- **Changes apply at once** – no restart; the intake picks up the new version on its next incident.
- Messages shown to users are plain text (no links except the configured ones), so a rule cannot inject HTML.

## Effort ≈ 3 days
| Step | Days |
|---|---|
| Tables, YAML import, triage reading from the database | 0.75 |
| Systems & outages page: edit, mark down / recovered, user messages | 0.75 |
| Rules page: builder, test against incidents, versions, create-from-incident | 1 |
| Known-issue conditions + pre-diagnosis matching | 0.25 |
| Export/import, tests, browser check | 0.25 |

Combined with the earlier plan (Jira format, KB after restart, "Answered by", ideas 1–3): about 7.5 days in total,
still inside Jan 30 if started now.

## Questions
1. Should rule and system changes go live immediately when L2 saves them, or wait for a **manager's approval**?
   (Recommendation for the POC: live immediately, audited, with the "test before saving" step mandatory.)
2. When L2 marks a system **down**, should users of the affected tasks be warned **before** they run the task
   (GenieGuard / task list), or only when a run fails? (GenieGuard is not built yet, so for now: only on failure.)
3. Should a **declared** outage also block the **auto-rerun** of affected tasks until it is marked recovered?
   (Recommendation: yes.)

---

## Status: built (Dec 2026)

| Plan item | Where |
|---|---|
| Systems, rules and versions in the database; YAML imported once on first start | `genie_ai/rules_store.py`, tables `systems`, `rules`, `knowledge_versions` |
| Changes apply without a restart | every save rebuilds the triage engine's rule set (`triage/knowledge.py`) |
| Safety on save: valid regex, no nested repetition like `(a+)+`, max 20 phrases × 300 chars, a timing test on recent incidents, no personal data (employee numbers, e-mails, ISINs …) | `rules_store.clean_rule / clean_system` |
| Mark a system down / recovered with a user message and ETA – Genie L2 **and the system's outage contacts** (any console user listed on the system) | `POST /systems/{id}/declare`, `POST /outages/{id}/recover`; Incidents → Systems & outages |
| A declared outage stops automatic reruns of every task that uses the system until it is marked recovered | `TriageEngine._decide_rerun` |
| Known issues get L2 match conditions, checked **before** diagnosis: a confirmed issue answers with the workaround and ticket key, no AI cost | `known_issues.match_conditions`, `TriageEngine._known_issue`; Known issue page → Match conditions |
| Rule builder with test against the last 30 days, order, on/off, history and "go back to this version" | Log intake → Known-error rules |
| "Make a rule from this" on an incident | incident page, next to "Close by hand" |
| Export from UAT / import to PROD with a preview of the differences (import: manager) | bottom of the rules page |

Answer order for a failed run: **system outage → known issue (L2 conditions) → approved answer → rule → KB → AI → ticket offer.**
`config/rules.yaml` and `config/dependencies.yaml` are now only the first-start seed; edit in the console afterwards.
