# Knowledge base from Jira epics

The team's Jira is not well maintained: "Resolution details" is often empty and the fix is hidden in the
comments. The knowledge base therefore treats every past ticket's fix as **evidence with a quality tier**,
not as a fact.

## 1 · Import (manager)
**Knowledge base → 1 · Import Jira → Import from Jira epics**

| Field | Meaning |
|---|---|
| Jira project | The project holding the prod-issue epics, e.g. `GIAT` (`GENIE_KB_JIRA_PROJECT_KEY`). It can differ from `GENIE_JIRA_PROJECT_KEY`, where the service raises new tickets. Empty = search every project. |
| Epics | One per line: the **Epic Name** (e.g. `GIAT 2026 Q1 - Prod Issues`) or the epic key. **Check epics** shows each epic's key and how it was found (Epic Name field, or exact epic summary). |
| Summary contains | Keep tickets whose summary has this word, any case, whole word (`IM` matches "IM - DMDS…", not "time"). Comma = any of. Empty = every ticket. |
| Extra JQL | Optional, ANDed to `"Epic Link" in (…)`, e.g. `status in (Resolved, Closed)`. `ORDER BY` is not allowed. |
| Comments per ticket | 0 = all; N = the last N (fixes are usually at the end). |

Tickets are read in batches (`GENIE_KB_JIRA_PAGE_SIZE`, default 50) with their comments; a ticket with more
comments than the search returned is completed page by page. At ~50 tickets per quarter a full year is 4–5 requests.
The fetched tickets hold personal data: they are masked during processing and the raw copy is deleted afterwards.
**Refresh from Jira** re-reads the same epics as a new import; approved fixes and AI results are carried over.
The CSV upload still works as before.

## 2 · Where is the fix? (automatic, no AI, no cost)
1. A filled **root cause / resolution field** (`GENIE_KB_JIRA_ROOT_CAUSE_FIELD`, `GENIE_KB_JIRA_RESOLUTION_FIELD`,
   or the mapped CSV columns) → **Tier A**. Junk values such as "NA", "done", "fixed" are ignored.
2. Otherwise the **description** is split by its headings. The team's layout is
   `Problem statement: … Resolution description: …`; variants are recognised too (Issue / Problem / Description,
   Root cause / RCA / Cause, Resolution / Fix / Solution / Workaround / Action taken), as plain text, `h3.` headings
   or `*bold:*`. Steps to reproduce, impact, resolution date and similar headings are never used as the fix, and
   placeholders ("TBD", "NA", "to be updated", "see comments") count as empty.
   - A filled **Resolution description** on a **resolved** ticket (Done / Closed / Resolved, or a resolution date)
     → **Tier A**, source *Description · Resolution section*.
   - Not resolved yet, or one of the last two comments says it did not work ("still failing", "reopened") → **Tier B**,
     so L2 checks it first.
   - The **Root cause** section, if any, becomes the cause. The **Problem statement** (not the whole description) is
     what new errors are matched against, so the search never matches on fix text.
3. Otherwise each comment gets an explainable score (shown on the Review page):
   cause words +3, fix words +3, action words (restarted, re-ran, cleared, granted…) +2, confirmation (working now,
   completed successfully) +2, steps +1, written by the assignee +1, near the resolution date +1, one of the last two +1,
   useful length +1; chasers ("any update", "gentle reminder", "please check") −4, automatic notifications −5,
   a question −2, very short −2, "thanks" only −3.
   The best comment with score ≥ `GENIE_KB_FIX_MIN_SCORE` (3) that says something about a cause, fix, action or
   confirmation becomes the fix → **Tier B**.
4. Nothing found → **Tier C** (symptom only; not in the index while "Require root cause or resolution" is on).

Tickets about the same problem share a **group** (same error signature, else the same main summary words), so the
review list can start with the most frequent problems.

On the Review page each ticket shows its description split by heading, with the section used as the fix highlighted,
and the **Fix from** filter counts tickets per source (description / comment / fix field / AI / reviewer).
Re-importing keeps every approve / reject decision already made on the same ticket.

Tickets the service raises use the same layout: `Problem statement:` at creation and `Resolution description:
To be updated` for L2 to replace when resolving, so they feed the knowledge base automatically.

## 3 · Optional AI read of the comments (manager)
**2 · Review fixes → Let the AI read the comments.** For Tier B/C tickets nobody has reviewed. The page shows the
ticket count and the maximum cost before you click. Masked text only, leak gate before the call and on the answer,
JSON schema, the cited comment numbers must exist, confidence ≥ 0.6, at most `GENIE_KB_AI_EXTRACT_MAX_DOCS` per click
and `GENIE_KB_AI_EXTRACT_DAILY_TOKEN_CAP` tokens per day (separate from diagnosis). A ticket is never sent twice.
Results are **Tier B**.

## 4 · Review (L2 and managers)
**2 · Review fixes** lists the newest version of each ticket, most frequent problem first, with the comments that were
used as evidence highlighted. **Approve** (optionally after editing the cause / fix) → Tier A; **Reject** → removed from
the index; **Undo review**. Anything typed is masked before it is saved. Rebuild the index afterwards (step 3).

## Who sees which fix
| Tier | Index | Search test / incident page (console) | User message (GenieGuard) | AI diagnosis prompt |
|---|---|---|---|---|
| A – field or approved | yes | yes, "verified fix" | yes | yes |
| B – comment or AI | yes | yes, "unverified fix – L2 only" | **no** | symptom only |
| C – no fix | only if allowed | – | – | symptom only |

Documents imported before this release have no tier and are treated as unverified: re-process (CSV) or import from
Jira again, then rebuild the index.
