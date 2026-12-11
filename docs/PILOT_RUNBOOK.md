# Pilot runbook (W6, Mon 25 – Fri 29 Jan)

The pilot runs the AI Support Service for the **10 pilot users on the IM PROD task**. It starts in **shadow
mode** (the service diagnoses every failure, users see nothing new) and goes **live** only when the go-live
criteria below are met. Everything here is operated from the web console: **Pilot control**, **Review queue**,
**Dashboard**.

## 1. Before the pilot (by Fri 22 Jan)

| # | Item | Owner | Where it shows |
|---|---|---|---|
| 1 | UAT server up as a Windows service, SQL Server database, S3 prefix `uat/`, intake enabled – installed and accepted per `DEPLOY_UAT_WINDOWS.md` §11 | Prod Support / infra | Pilot control → Readiness (Service) |
| 2 | AI platform: DSP sample request received, embedding + GPT model configured, index v1 built from the Jira export | Dev | Readiness (Diagnosis) |
| 3 | 30 failed IM PROD logs replayed and reviewed, ≥ 80% correct | Prod Support | Readiness: "Replay accuracy" |
| 4 | Write-step messages for IM PROD set (`GENIE_WRITE_STEP_MARKERS` and `GenieGuard.json`) | Genie team | Readiness + sign-off |
| 5 | Jira service account + test project; Entra app + shared mailbox; allow-list; pilot users' emails | Prod Support / M365 admin | Readiness (Jira, Email, Pilot) |
| 6 | GenieGuard in the IM PROD task package; wrapper starts it; signed / allow-listed | Genie team / desktop | Sign-offs |
| 7 | GenieGuard UAT test script (`GENIEGUARD.md` §6) passed on one pilot machine, plus: **shadow status → user sees only "email support"** | Dev + 1 pilot user | Readiness: "GenieGuard reports received" |
| 8 | Rollback rehearsed (§5): each kill switch, shadow ↔ live, GenieGuard `Enabled: false` | Prod Support | Sign-off "Rollback tested" |
| 9 | Pilot users briefed (§7) | Prod Support | Sign-off |
| 10 | Review rota agreed: who works the Review queue each morning and afternoon | Prod Support lead | Sign-off |

Set `GENIE_PILOT_MODE_DEFAULT=shadow` (the default) and `GENIE_PILOT_USERS=[...]` before the first start.

## 2. Week plan

| Day | Mode | What happens |
|---|---|---|
| **Mon 25** | Shadow | Users work as today. Every failure is reported by GenieGuard and diagnosed silently. 10:00 and 15:00: reviewer marks each new incident correct / wrong in the Review queue and notes what L2 actually did. |
| **Tue 26** | Shadow | Same. 16:00 **go-live check** (§3) with the Prod Support lead and the Genie team. |
| **Wed 27** | Live from 09:00 (if §3 passed) | Users see answers; safe reruns; Jira tickets and emails. Reviewer checks the queue twice a day; Prod Support watches the Notifications page in the first hour. |
| **Thu 28** | Live | Same. 16:00: freeze the numbers for the pack (§6). |
| **Fri 29** | Live | 11:00 demo and **go / no-go** decision. |

If §3 fails on Tuesday, stay in shadow, fix, and re-check Wednesday 16:00. The go / no-go can be taken on
shadow results (accuracy, tickets avoided, cost, leaks); only the response-time and fix-on-rerun measures need
live days.

## 3. Go-live criteria (shadow → live)

All of these, checked on **Pilot control** and the **Dashboard** (7 days, replays excluded):

1. Readiness: **0 blocking** checks, run *with connection tests*.
2. All **10 sign-offs** signed.
3. Shadow incidents reviewed: every incident from Mon–Tue has a verdict, and **≥ 80% correct** (combined with
   the replay set if fewer than 10 shadow incidents).
4. **No unmasked data**: leak gate shows 0 calls blocked that were not explained; a spot check of 5 incidents'
   evidence and 2 Jira previews by the reviewer.
5. No GenieGuard problem reported by pilot users (stuck window not released, wrong dialog, slow start).

Go live: **Pilot control → Go live…** (the dialog repeats any open items). Takes effect within seconds; the
next GenieGuard run shows answers.

## 4. Daily routine (shadow and live)

* **Morning (by 10:00)** – read the daily report email (sent 06:00 UTC to Prod Support).
  Work the **Review queue**: *Not identified* and *AI answers* tabs → mark correct / wrong (pick the right
  category); approve good answers as **verified answers** (next time: 0 tokens). *Advice did not fix it* → fix
  or withdraw the verified answer. *Tickets to raise* → should be empty when Jira is automatic; otherwise create
  or retry.
* **Afternoon (15:00)** – same queue pass; check **Notifications** for failed or blocked emails; check
  **Systems & outages** and recover any outage that is over (affected users are told).
* **Dashboard** – watch the six measures; the *Repeat errors* list feeds the verified answers and the rules
  backlog.
* Log anything odd (wrong answer shown to a user, email to the wrong person, slow answer) in the pilot issues
  list with the incident number.

## 5. Rollback ladder

Use the smallest step that removes the problem. Steps 1–2 take seconds and need no deployment.

| Step | Problem it solves | How | Effect |
|---|---|---|---|
| 1a | A rerun did something wrong | Pilot control → **Automatic reruns** off | No automatic reruns anywhere; users can still rerun themselves |
| 1b | AI answers are poor or the AI platform misbehaves | **AI diagnosis** off | Rules, verified answers, past tickets only; the rest → "not identified" + ticket |
| 1c | Wrong or noisy user emails | **Emails to bot users** off | Prod Support emails continue |
| 1d | Jira tickets wrong / duplicated | **Create Jira tickets automatically** off | Requests wait in *Tickets to raise* |
| 2 | Users are confused or answers are wrong in general | **Back to shadow** | Users see today's process immediately; diagnosis continues |
| 3 | GenieGuard itself causes trouble (start-up, stuck, antivirus) | `"Enabled": false` in `GenieGuard.json` in the task package | GenieGuard just runs the bot (pass-through) |
| 4 | Anything worse | Wrapper starts the bot directly again | Exactly today's set-up |

If the central service is down, GenieGuard shows "email support" after 2 minutes and returns the bot's exit
code, so users are never blocked.

## 6. Go / no-go pack (Fri 29 Jan)

1. **Dashboard** for the pilot window (print to PDF), with the six measures and their status.
2. **Incidents CSV** (Pilot control → Download; no employee numbers or machine names).
3. Shadow vs live: shadow-day accuracy and the live-day measures, labelled separately. Replays shown separately.
4. **Cost**: tokens and dollars per failure and per day; projection for all bots at current volume.
5. **Safety**: leak-gate counts, the masking review sign-off, any pilot issues and how they were handled.
6. **User feedback**: 3 questions to the pilot users on Thursday (Was the message clear? Did it save you a
   support email? Any problem with GenieGuard?).
7. **Recommendation** and next steps (more bots, verified-answer backlog from repeat errors, items deferred in
   `POC_TIMELINE.md` §4).

**Sample size caveat:** at about 5 failures a day, the live days give roughly 10–15 incidents. Present the
measures with their counts (the dashboard shows *n*), and use the replay set and shadow days as supporting
evidence rather than claiming precision.

## 7. Pilot user briefing (email / Teams, send Thu 21 Jan)

> **Subject: Genie Bot pilot – faster help when IM PROD fails (from Mon 25 Jan)**
>
> From Monday 25 January, IM PROD starts through a small helper called **GenieGuard**. You run the task exactly
> as today.
>
> **Monday–Tuesday:** nothing changes for you. If the bot fails, contact support as usual – we are testing in the
> background.
>
> **From Wednesday (we will confirm):** if the bot fails or freezes, GenieGuard closes it and shows you, within a
> minute, what went wrong and what to do – for example "a file you need is open – close it and press Rerun", or
> "the Pricing API is down – no action needed, we will tell you when it is back". If it needs Genie support,
> you can review and send a pre-filled ticket with one click and you will get the ticket number by email.
>
> Messages marked **"AI suggestion – not verified"** are suggestions; if unsure, use **Email support** as before.
>
> Questions or anything odd: reply to this email or contact Prod Support. Thank you for helping us test this.
