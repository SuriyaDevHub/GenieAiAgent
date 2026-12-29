# Knowledge base – one article per problem

Genie Pulse turns past Jira tickets into **knowledge articles**: one article per problem and root cause, backed by
every Jira ticket that describes it. Users are answered from published articles, not from single tickets.

How tickets get into the service (epics, headings, where the fix is found) is in `KB_FROM_JIRA.md`. This page covers
what happens after that.

## The flow

```
Jira tickets ──► value filter ──► case card per ticket ──► group into articles ──► review queue ──► published
   (sync)        drop noise       rules first, AI only     same bot + same error,    Ready / Needs     answers users;
                 (free)           where rules found        then by meaning           a fix / One-offs  Validated after
                                  nothing (5 per call)                                                 a real rerun
```

Grouping runs automatically after every import, sync and AI read. Nothing needs a separate "find similar" click.
There is **one level of groups**: an article per problem and cause. (The earlier "problem families" and lanes were
removed in Dec 2026 – they added a level without making review faster.)

## 1 · Value filter – what is left out

Many Jira tickets teach nothing about fixing a bot. These are left out of the knowledge base, with the reason shown
on **Import & settings → Left out**:

- access or set-up requests ("please give me access to…", "install…");
- "how do I…" questions;
- tickets closed as *Duplicate*, *Won't fix* or *Cannot reproduce* with no cause and no fix;
- tickets whose comments are only chasers, thanks or automatic messages.

A ticket that has a real error, cause or fix is never left out by these rules. **Bring back** keeps a ticket in the
knowledge base for good (stored in the database, audited); **Leave out again** undoes it.

## 2 · One case card per ticket

Every ticket is read into the same small card: **problem, error, cause (confirmed / suspected / unknown),
workaround, fix, and where it came from** (with a short quote).

**Rules first (free, always).** In order:
1. *Resolution description* heading in the description, or the Jira resolution field (Tier A, confirmed).
2. The best-scored comment that describes a fix (Tier B, suspected) – informal ones such as "cleared the cache,
   rerun worked" count.
3. Nothing found (Tier C).

**AI only where the rules found nothing.** A manager clicks **Import & settings → Read tickets with AI** once after
an import. The AI reads only tickets with no fix or no cause, **5 tickets per call** (the instructions are sent once
per call, which roughly halves the cost), and the cost and token estimate is on the button before the click.
- Masked text only; leak gate per ticket (fail closed); stops at today's token cap and continues next time.
- Answers are saved per ticket; a ticket is never paid for twice unless it changes.
- A cause is *confirmed* only when the ticket says so; early guesses are kept apart.
- An AI-found fix stays L2-only until L2 publishes the article.

L2 can also read a single ticket with AI from its article (cost shown first).

## 3 · Grouping into articles

**Step A – exact signals (free, certain).** Tickets of the same bot share an article when any of these match:
L2 marked them "same", a Jira *Duplicate* link, the **same bot + same error** (the error signature, or the
normalised error text – generic messages such as "Object reference not set…" alone do not count), the same problem
text, or the same normalised title.

**Step B – by meaning.** A ticket with no exact match joins the most similar article **of the same bot** when the
average similarity of their problem text is at least **0.85**; otherwise it stays on its own. 0.70–0.85 is shown as
*related* only.

**Never together:** different bots; two *confirmed* causes that clearly disagree; pairs L2 marked "different"; two
articles L2 already owns. Published, edited, retired or archived articles keep their tickets; a ticket L2 moved by
hand stays where L2 put it.

**Check before regrouping** (Import & settings, manager) runs the grouping as a dry run and shows it next to the
stored articles: how many articles, how many with 2+ tickets, how many single tickets, and – when L2 has answered
spot checks – how well each agrees with L2. Nothing is written.

## 4 · The article

Every article has: title, problem, error signatures, root cause and whether it is confirmed, every distinct fix and
workaround **with the Jira ticket it came from**, conflicts, the member tickets with why each one is there, related
articles, a quality checklist, and its version history.

**What to tell the user** (optional) is the Business Ops wording users see; it must pass the plain-language check. If
it is empty, users get the standard plain text for that problem type.

## 5 · Lifecycle

| Status | Meaning | Answers users? |
|---|---|---|
| Draft | Created by grouping, not reviewed | No (L2 sees it as a lead) |
| To review | L2 sent it back, or it needs a decision | No |
| Published | L2 approved it (publish = approve) | Yes, if the cause is confirmed and it has a fix or workaround |
| Revalidate | Published, but a new ticket joined or a member was reopened | Yes, until L2 checks it |
| Kept for reference | Useful context, not an answer (often a one-off) | No – L2 can still find it in Ask |
| Retired / Archived | No longer valid / not useful | No |

- **Validated:** a published article becomes *Validated* once a **real** user's rerun worked after Genie Pulse
  answered with it. Simulated runs and test reruns never count. The Review figures show **Proven by reruns this
  month**.
- **Auto-publish:** an article whose fix is in Jira's *Resolution description* on a resolved ticket, with a confirmed
  cause and no conflict, is published automatically and labelled so (switch on Import & settings).
- **Unconfirmed cause:** the article can be published but is **L2 only** – used as context for L2 and the AI, never
  shown to users.
- Every save is a new version; **History → Restore** brings back an older one.

## 6 · The Knowledge section

| Tab | Who | Use it to |
|---|---|---|
| **Review** | L2, managers | The review queue (below), with the figures on top. |
| **Published** | L2, managers | Browse and edit published articles (or any status); **Try a question** shows what a user would get for an error. |
| **Import & settings** | L2: left-out tickets and spot check. Managers: everything | Jira sync, AI read, AI fix suggestions, grouping settings, check before regrouping, left-out tickets, imports and the index. |

### Review queue

Pick a bot (or all bots), then a bucket:

| Bucket | What is in it | What to do |
|---|---|---|
| **Ready to publish** | A cause and a fix from Jira or L2, seen in 2+ tickets or confirmed, no conflict; also published articles to revalidate | Read the card (cause and fix are on it), then **Publish all N ready** or tick some and **Publish N selected** – with **Undo** |
| **Needs a fix** | 2+ tickets, but the cause or the fix is missing | **Suggest a fix with AI for N · ~tokens · $** (Stop at $ limit) or write it |
| **One-offs** | A single ticket that is not ready | Publish when it has a fix, **Keep for reference**, or **Archive** |

**Quality checklist** on every card: must-haves to publish are a title, the problem, and a workaround or fix. The
others (cause confirmed, workaround for the user, fix from Jira or L2, seen in 2+ tickets, bot known) raise the bar
shown on each card. *Publish all* only takes cards with the must-haves.

**Fixing the grouping** on an article: **Split ticked tickets** into a new article, and per ticket **Move to KB-n /
a new article**. Merging is below. All are reversible and audited.

### AI possible root causes (with the fix, one call)

When an article has no cause written down, **Suggest cause & fix (AI)** on the article (or **Suggest cause & fix with
AI for N** in *Needs a fix*, or **Suggest causes & fixes for knowledge gaps** on Import & settings) asks the AI in
**one call** for:
- **up to 3 possible root causes, most likely first**, each with a confidence, the evidence it rests on (a ticket or
  comment, the exception glossary, a system the bot uses, or a similar article whose cause L2 confirmed) and **how to
  confirm it**;
- the fix and workaround as before. An article that already has a fix asks for the cause only.

If nothing supports a cause the AI returns none ("not enough evidence") – it is told never to guess. Masked text,
leak gate, cost on the button (~$0.002 an article); answers are saved, so an article is never asked twice unless L2
asks again.

- **Use this cause** sets it as the article's cause marked **Cause suspected** ("AI cause accepted by L2" in the
  history). The AI never confirms a cause – L2 changes it to confirmed after checking.
- **Dismiss these causes** hides them. Cards show **AI cause ready** while a suggestion waits.
- An AI cause on its own never makes an article Ready. Once L2 accepts it, it counts as L2's (suspected) cause: with a
  fix from Jira or L2 and 2+ tickets the article can be **Ready to publish**.
- The Review figures show **AI causes accepted · dismissed**.
- Causes are never shown to users.

**Publishing one-offs together.** Open each one-off, check the cause and fix (**Use as draft** fills them from the AI),
and **Save**. The card then shows **Saved – ready** (or **Saved – needs a fix** if it has no fix or workaround yet).
**Publish all N saved one-offs** in the One-offs bucket publishes every saved one that has a fix or workaround – tick
cards to publish only some. One-offs nobody has saved are never published this way. **Undo** takes the whole batch
back to review. AI fixes stay L2-only until a real rerun proves them, as for any article.

**Daily limit.** All L2 advice (cause & fix suggestions, code fixes, "same problem?" checks) shares one part of the
daily AI token cap: **Admin → Pilot control → AI share for L2 advice**, default 20%, allowed 5–80%. The estimate on
the bulk buttons says how many articles fit today and how many days the whole run takes. To process every one-off in
one go, raise the share (e.g. to 60%), run it, then set it back. Changes are in the audit log.

Incidents: the AI suggestion for L2 on an incident now also lists up to 3 possible causes with evidence and how to
confirm each (advice only; never sent to Jira).

### Merging related articles

- **Possible duplicates banner** above the buckets: "N possible duplicates – Review them" lists pairs of articles of
  the **same bot** whose tickets mean nearly the same (similar ≥ **0.78**, *Suggest merging from* on Import &
  settings), most likely first, with why: *similar problem 0.84*, *same error*, *same task*, *same cause*, or a red
  *confirmed causes differ*. Free – it reuses the stored embeddings.
- **Not the same** remembers the answer for the tickets of both articles: the pair is never suggested or grouped
  together again.
- **Ask AI: same problem?** (optional, on click, cost on the button, about $0.001) answers same / different / not
  sure with a reason. Masked text, advice only.
- **Compare & merge** opens a preview before anything changes: which article is kept (default: the published one,
  then the one with more tickets), which title and problem, and – if two confirmed causes disagree – which cause
  (L2 must choose; the others stay as "other causes"). It lists every fix and workaround after the merge, each
  still linked to its Jira ticket, with duplicates dropped, the ticket count and the status after.
- **Several at once:** on an article, tick related articles (or type any KB-n) and **Compare & merge 3**. Up to 6
  articles in one merge.
- **A published article stays published**; its history says what was merged in. The merged articles are retired
  and point to it.
- **Undo merge** (in the dialog and under **Merges** on the article) puts the articles, their tickets and the kept
  article back as they were – as long as the kept article was not edited since; otherwise use History → Restore.
- Articles of different bots are never merged, merges are never automatic, and a regroup never undoes a merge.

**AI fix suggestions** read each article's tickets – the *Resolution description* when there is one, the comments,
and what was tried – and draft a separate workaround and fix, naming the tickets they used, labelled "AI suggestion –
not from Jira". At the platform price (~$1 per 1M input tokens, ~$1.2 per 1M output) one costs about $0.001–0.003.
They stay L2-only until a real rerun proves them.

## 7 · Ask

Search mixes three signals: `0.45 meaning + 0.35 exact words (error codes, names) + 0.20 status and bot/task`.
Published articles rank above drafts; L2-only articles are marked. **Explain with AI** only uses the articles found,
cites them by key, and is never sent to users.

## 7a · Optional spot check

Import & settings offers pairs that were grouped **by meaning** (not by the same error or title), a few each month.
L2 answers *Same problem* / *Different problems* when they have time – it is never required. Answers become rules for
the next grouping and give the precision and recall shown next to it.

## 8 · Keeping it up to date

**Import & settings → Keep in sync with Jira**: *Sync now* reads tickets updated since the last sync (with a 24-hour overlap), including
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
- **Import & settings → Suggest fixes for knowledge gaps** (managers) asks for every article without a fix or a suggestion, up to 50 per click, as a background job. The total cost is shown first and it stops at today's AI share for L2 advice.
