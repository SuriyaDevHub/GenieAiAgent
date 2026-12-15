# Final plan – Jira ticket format, KB after restart, "who answered" on every incident

Status: **plan, not built.** Nothing in `connectors/` changes except one new method you copy (A6).
`config.py` / env files: only the default label value changes.

Decisions taken (14 Dec):

| # | Decision |
|---|---|
| D1 | Jira shows **users as a count** ("4 users"); the console keeps showing the real user IDs (admin/manager) |
| D2 | The service's own labels (`genie-run-…`, `genie-sig-…`, `genie-task-…`, `genie-bot-…`, `genie-ki-…`) are removed |
| D3 | The built-in Jira connector gets `update(key, fields)`; you copy it into your `connectors/jira.py` |
| D4 | The new format applies to **new tickets only**; existing open tickets are left as they are |

---

## A. Jira ticket in the standard format

### A1. Summary
`<Bot> - <Task> - <one-line issue>` e.g. `IM - DMDS Bond Set-up - Bot failed to interact with a button or checkbox`
(no task → `<Bot> - <one-line issue>`; masked; cut to 255 chars). Known-issue and regression tickets use the same form;
a regression adds ` (regression of GIAT-77)` at the end.

### A2. Labels
`GENIE-AI-Support` always, `KI-<n>` when the ticket belongs to known issue n. Nothing else.

### A3. Description
```
h3. Problem statement:
<error, last step, failed items – masked except real ISIN/SEDOL/CUSIP/trade/account IDs (D-16)>

(Dec 2026: the AI-RCA section and the log excerpt were removed – no AI analysis and no log lines go to Jira.
Older tickets that still have an AI-RCA heading keep updating; that section is left as it is.)

h3. L1 Resolution Provided:
<the steps the user was shown, or L2's workaround for a known issue>

h3. Users Affected:
4 users · 9 runs · first 12 Dec 09:14 · last 14 Dec 18:34 (IDs in the Genie console: <link>)

h3. Log File Path(s):
Incident 7 – 14 Dec 18:34 – <console link>       ← one line per run, latest 50, "… and N more"

h3. L2 RCA:
To be filled by L2

h3. L2 Resolution:
To be filled by L2

----
Genie reference: KI-12 · created by Genie AI Support      ← small footer, used to find the ticket again
```
**Log paths:** the S3 file names start with the employee number, so with D1 the raw path cannot go into Jira.
Each line links to the incident in the console instead, where L2 (admin) sees the real S3 path and user ID.
*If you want the raw S3 paths in Jira after all, that is the same InfoSec question as user IDs – tell me.*

### A4. Updating the description when more incidents join
- Triggered when an incident is attached to a known issue / ticket that already exists.
- The service re-reads the description from Jira **just before writing**, replaces only its own sections
  (Problem statement / AI-RCA / L1 Resolution only if still empty; Users Affected and Log File Path(s) always) and
  keeps **everything else exactly as found** – L2 RCA, L2 Resolution and any other text L2 typed.
- At most one update per ticket every 15 minutes (a burst of failures = one edit); the daily counts comment stays.
- If the description no longer has the expected headings (L2 rewrote it), the service does **not** overwrite it:
  it adds a comment with the new counts instead and notes this on the known-issue page.
- Tickets created before this change (D4) are never rewritten; they keep getting the daily comment only.

### A5. Finding the ticket again without labels (D2)
The Jira key is stored in the database the moment Jira returns it. The weak spot is a crash **between** Jira
creating the ticket and the key being saved – a retry would then create a duplicate. Guard: before creating, the
service searches the project for the footer text `Genie reference: KI-12` (or `R-<run id>` for single incidents);
if found it links to that ticket instead of creating a new one.

### A6. Connector
New method in the built-in `connectors/jira.py`: `update(key, fields)` → `PUT /rest/api/2/issue/{key}`
(plus reading the description through the existing `search(…, fields="description")`).
Copy it into your connector. Until it is there the service falls back to comments and the contract check says so
(it is optional, like `reopen` / `link`).

---

## B. KB (embedding index) missing after a local restart

How it works today: at start the service loads the **active** index version from `data/index/v<n>`; if the
file is missing or damaged it restores it from the S3 snapshot. Any failure is only written to the log and the
service then runs **without** the KB for its whole life – nothing retries and the console only shows "no index".

Likely causes on your laptop (the start-up log line `active index v… not loaded: …` tells which):
1. **The S3 bucket is a Genie Auth passkey fetched with the logged-in user's PSID** – at start nobody is logged
   in yet, so restoring from the snapshot fails, and it is never tried again after you log in.
2. **Relative paths** – `data/` is relative to the folder uvicorn is started from; starting from another folder
   (or a freshly unzipped copy) means the files are not where the database says.
3. The embedding model in `.env` changed since the index was built (vectors would not match).

Fix:
- **Self-healing load:** if an active version exists but is not loaded, the service retries every poll cycle
  and immediately after a successful login (when the passkeys arrive), until it loads.
- **Stored paths are made absolute / resolved against `GENIE_DATA_DIR`**, so the start folder no longer matters.
- **Visible state everywhere:** the header shows `KB v3 · 128 docs` or a red `KB not loaded – <reason>`;
  Embeddings page gets a **Reload index** button and the reason.
- **Model mismatch** is detected and reported ("index built with X, service uses Y – rebuild") instead of silently
  searching with the wrong vectors.
- **No silent AI spend:** while the KB is not loaded, each incident records "KB not available" so it is clear why
  the AI answered.

---

## C. Show who answered – KB, rule, AI … for every scenario

### C1. Flow issue found
Today a strong KB match is used **only if the matched ticket's text also matches a known-error rule**.
If no rule fits, a Tier-A KB fix is ignored and the incident goes to the AI (cost, and labelled "AI").
The user steps shown on a KB match also come from the rule, not from the ticket's fix.

Fix: a strong match on an **approved (Tier A)** ticket answers by itself – its resolution text becomes the user
steps; the category comes from the rule if one matches, otherwise from the ticket's stored category, otherwise
"needs L2". A Tier B match never answers users; it goes to the AI as context and to L2 as a hint.

### C2. One "Answered by" value for every incident

| Answered by | When | User sees | Cost |
|---|---|---|---|
| **Known issue (L2)** | the incident joined a confirmed known issue | L2 workaround + "known issue GIAT-x, L2 is on it" | 0 |
| **System outage** | a dependency is down | outage message | 0 |
| **Approved answer** | L2 saved an answer for this exact error | that answer (proven / not yet proven) | 0 |
| **Rule** | a known-error rule matched | rule steps | 0 |
| **KB – GIAT-123** | strong match to an approved past ticket | that ticket's resolution | embedding only |
| **AI + KB** | AI answered using similar past tickets as context | AI answer, tickets listed | tokens |
| **AI** | AI answered, no useful KB match | AI answer | tokens |
| **No answer** | nothing confident / AI off / budget used up | "we've prepared a ticket" | 0 |

Each value also records **why the earlier steps did not answer** (e.g. "KB best match GIAT-88 at 0.71, below
0.85" or "KB not loaded"), shown as a short line under the badge.

Shown on: incident page (big badge + reason), incidents list (column + filter), Known issues, Fetch-logs
results per task (counts per source), Home (share of answers by source = how much the KB saves), and in Jira under
AI-RCA ("Answered by: KB – GIAT-123").
Old incidents keep their stored source (`history` is shown as "KB").

---

## D. Problems found in the current approach (fixed as part of this work)

| # | Problem | Risk | Fix |
|---|---|---|---|
| 1 | The new description has **"L1 Resolution Provided:"** – the KB reader treats "resolution provided" as the fix heading, and "AI-RCA" can be read as the root cause | our own L1/AI guess would come back from Jira as a **Tier A approved fix** (self-reinforcing wrong answers) | KB reads only **L2 RCA / L2 Resolution** (and old headings) as cause/fix; AI-RCA and L1 Resolution are never used as fix; "To be filled by L2" = empty → falls back to comments |
| 2 | KB symptom text for our own tickets would include the L1/AI sections | search matches on our own advice instead of the problem | symptom = Problem statement only |
| 3 | Known issue Done → user email reads "Resolution description" | with the new layout it would find nothing | reads **L2 Resolution** first, then the old heading |
| 4 | KB answer requires a rule match (C1) | approved fixes ignored, AI paid for instead | C1 |
| 5 | Index load failure is silent and permanent (B) | the whole KB is unused after a restart | B |
| 6 | Duplicate check relies on labels being removed (A5) | duplicate tickets after a crash | footer reference search |
| 7 | Description rewrite could overwrite L2 edits | lost L2 notes | re-read + replace own sections only; never overwrite an unexpected layout (A4) |
| 8 | Raw S3 log paths contain employee numbers | user IDs in Jira despite D1 | console links in Jira (A3) |
| 9 | Users Affected list could grow without limit | Jira 32 k description limit → update fails | counts + latest 50 lines |

Checked and fine: masking/leak gate before every AI and Jira call, DEV never emails users, UAT allow-list,
TLS verification, secrets only from passkeys, viewers never see user IDs.

---

## E. Order and effort (≈ 3 days)

| Step | Work | Days |
|---|---|---|
| 1 | B – index self-heal, absolute paths, status + reload | 0.5 |
| 2 | C – KB answers on its own, "Answered by" everywhere | 1 |
| 3 | A – new summary/labels/description, update-on-join, footer reference, connector `update` | 1 |
| 4 | D1–D3 – KB reader / Done email use L2 sections | 0.25 |
| 5 | tests, browser check, docs | 0.25 |

## What you do after it is built
1. Copy `update(key, fields)` into your `connectors/jira.py`; run `python -m genie_ai.contract_check`.
2. Pull, `npm run build`, restart; check the header shows the KB version.
3. Raise one test ticket and check the summary, labels and the 7 sections in gojira.
