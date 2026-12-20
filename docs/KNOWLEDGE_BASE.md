# Knowledge base – one article per problem

Genie Pulse turns past Jira tickets into **knowledge articles**: one article per problem and root cause, backed by
every Jira ticket that describes it. Users are answered from published articles, not from single tickets.

How tickets get into the service (epics, headings, where the fix is found) is in `KB_FROM_JIRA.md`. This page covers
what happens after that.

## The flow

```
Jira tickets ──► read (rules, free) ──► optional AI read ──► group into articles ──► L2 review ──► published
   (sync)          problem, cause,        structured,          similar problem +       publish =      answers users
                   fix, workaround        with evidence        same cause, same bot    approve
```

Grouping runs automatically after every import, sync and AI read. Nothing needs a separate "find similar" click.

## 1 · Reading each ticket

**Rules (free, always):** the problem statement, symptoms, error signatures, root cause, fix and workaround are taken
from the description headings, the fix fields and the best comments (see `KB_FROM_JIRA.md`). A cause is
*confirmed* only when it comes from a field or a heading on a resolved ticket; a cause found in a comment is
*suspected*.

**AI read (optional, costs tokens).** The AI reads the description and comments in order and returns, as JSON:
problem, symptoms, error signatures, suspected causes, confirmed cause, investigation, fix, workaround, validation,
prevention, and **evidence** (which comment or the description says so). Rules:
- A cause is only *confirmed* if an evidence item says so; otherwise it is stored as *unconfirmed*. Early guesses
  that were later disproved are kept apart.
- Evidence pointing at a comment that does not exist is dropped.
- Masked text only; leak gate before and after; a ticket is never paid for twice unless it changed or someone
  forces it.

Two ways to run it:

| Where | Who | What |
|---|---|---|
| **Sources → Read tickets with AI** | manager | All tickets not read yet, tickets without a fix first. Shows how many, tokens and maximum cost before the click; at most `GENIE_KB_AI_EXTRACT_MAX_DOCS` per click; stops at `GENIE_KB_AI_EXTRACT_DAILY_TOKEN_CAP` tokens a day and continues next time. |
| **Review / Articles → ticket → Actions → Extract with AI** | L2 and managers | One ticket, cost shown first. Use it when an article has a gap or a doubtful cause. |

An AI-found fix is Tier B (L2 only) until L2 publishes the article.

## 2 · Grouping into articles

Each pair of tickets of the **same bot** gets a similarity score from 0 to 1:

`score = 0.25 problem + 0.20 symptoms + 0.25 cause + 0.15 error signatures + 0.15 bot/task`

- Problem, symptoms and cause are compared by meaning (embeddings, cached). Error signatures by exact overlap.
- A part missing on either ticket (for example no cause yet) is left out and the others re-weighted, so a missing
  cause is "unknown", not "different".
- **Always together:** a Jira "duplicates" link, or the same problem text.
- **Never together:** different bots, or two *confirmed* causes that disagree (cause similarity below 0.60) – the
  tickets stay apart and both articles show the conflict.
- Only the 25 most similar tickets are compared for each ticket, so 5,000 tickets stay fast.

Tickets join an article when their average score with its members is at least **0.85**. Between 0.85 and 0.95 the
article is marked **Check grouping**; 0.70–0.85 is only shown as *related*. All thresholds and weights are editable
on **Sources → Grouping settings** (manager).

Articles that L2 has published, edited, retired or rejected keep their tickets when grouping runs again. A ticket L2
moved by hand stays where L2 put it.

## 3 · The article

Every article has: title, problem, symptoms, error signatures, root cause and whether it is confirmed, every distinct
fix and workaround **with the Jira ticket it came from**, investigation, validation and prevention notes, conflicts,
the member tickets with why each one is there, related articles, and its version history.

**What to tell the user** (optional) is the Business Ops wording users see; it must pass the plain-language check. If
it is empty, users get the standard plain text for that problem type.

## 4 · Lifecycle

| Status | Meaning | Answers users? |
|---|---|---|
| Draft | Created by grouping, not reviewed | No (L2 sees it as a lead) |
| Review | L2 sent it back, or it needs a decision | No |
| Published | L2 approved it (publish = approve) | Yes, if the cause is confirmed and it has a fix or workaround |
| Revalidate | Published, but a new ticket joined or a member was reopened | Yes, until L2 checks it |
| Retired / Rejected | No longer valid / not useful | No |

- **Auto-publish:** an article whose ticket has a Resolution field or Resolution description on a resolved ticket,
  with a confirmed cause, no conflict and no grouping doubt, is published automatically and labelled so.
- **Unconfirmed cause:** the article can be published but is **L2 only** – it is used as context for L2 and the AI,
  never shown to users.
- Every save is a new version; **History → Restore** brings back an older one.

## 5 · The Knowledge section

| Tab | Who | Use it to |
|---|---|---|
| **Overview** | L2, managers | See the pipeline (tickets → read → grouped → reviewed → published), gaps and grouping quality; answer optional "same problem?" pairs. |
| **Review** | L2, managers | Work the queue: *To review*, *Check grouping*, *Gaps* (no fix yet), *Auto-published*. Three panels: list, article, tickets. |
| **Articles** | L2, managers | Browse and edit every article; search by title, error, `KB-12` or a Jira key. |
| **Ask** | L2, managers | Paste an error and see matching articles (free). **Explain with AI** writes an answer from the articles found, with the cost shown first. |
| **Sources** | managers | Jira sync, AI read, grouping settings, imports and the index. |

Grouping actions on an article: **Grouping is right**, **Split ticked tickets** into a new article, **Merge into
KB-n**, and per ticket **Move to KB-n / a new article**. All are reversible and audited.

## 6 · Ask

Search mixes three signals: `0.45 meaning + 0.35 exact words (error codes, names) + 0.20 status and bot/task`.
Published articles rank above drafts; L2-only articles are marked. **Explain with AI** only uses the articles found,
cites them by key, and is never sent to users.

## 7 · Optional: "Same problem?" pairs

The Overview tab offers borderline pairs (score near the threshold). L2 can answer *Same* / *Different* / *Not sure*
whenever they have time – it is not required. Answers are stored as fixed links for grouping and give the
**precision** and **recall** shown on Overview, so the thresholds can be tuned with real data.

## 8 · Keeping it up to date

**Sources → Jira sync**: *Sync now* reads tickets updated since the last sync (with a 24-hour overlap), including
Genie Pulse's own Done tickets; *Full refresh* re-reads every epic. A schedule (every 1–24 hours, or off) runs it
automatically. Changes regroup the articles and rebuild the index; a reopened member sends its article to
*Revalidate*.

## 9 · What users see

The diagnosis engine searches the index. A published article with a confirmed cause and at least one fix or
workaround answers the user directly ("Knowledge base – KB-n (from N Jira tickets)" on the incident). Everything else
is context for L2 and the AI only. Old approved problem groups (`GRP-n`) were converted into published articles on
first start.

## AI fix suggestion for an article (Dec 2026)

For an article with no fix (a knowledge gap), or any article L2 wants a second opinion on.

- **Article page → Suggest a fix (AI)…** shows the estimated tokens and cost first. Nothing is sent until L2 clicks.
- **What the AI gets (masked):** the article's title, problem, symptoms, error signatures, root cause and its status, other suspected causes, up to 8 of its Jira tickets (summary, cause, what was tried), up to 3 similar published articles, and the Genie exception glossary.
- **What it returns:** a fix, a workaround, plain wording for the user, checks that show it worked, a confidence and the tickets it was based on. It may say there is not enough evidence. The answer is kept on the article, so opening it again costs nothing; **Ask again** pays for a new one.
- **Use as draft** adds the fix and workaround as solutions marked **AI**.
- **AI solutions are L2-only until proven.** They are never shown to users and don't make an article answer users, even when it is published. L2 clicks **Mark proven…** and names an incident where the user's rerun worked with that fix; test uploads and simulated runs don't count. From then on the solution is used like any other.
- **Sources → Suggest fixes for knowledge gaps** (managers) asks for every article without a fix or a suggestion, up to 50 per click, as a background job. The total cost is shown first and it stops at today's AI share for L2 advice.
