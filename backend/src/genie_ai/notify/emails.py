"""Every email the service sends, as pure functions: data in, (subject, html) out.

events.py loads the data and queues the result; the template gallery renders the same functions with sample data,
so what L2 previews is exactly what users receive. Bot-user emails use plain language and never link to Jira or the
console (business users have neither); Genie-team emails carry counts, never user IDs.
"""

from __future__ import annotations

from genie_ai.notify.templates import Email, console_url, jira_url

Mail = tuple[str, str]  # (subject, html)
RERUN_TEXT = {"auto": "The task was rerun automatically.", "on_recovery": "It will be rerun when the system is back.",
              "offer": "You can rerun the task now.", "after_user_fix": "Rerun the task after the steps above.",
              "none": "Please do not rerun it until support has looked at it."}
AUTO_REPORT = "If it fails again, GenieGuard reports it automatically – no need to email support."


def _plain(text: str, fallback: str = "") -> str:
    """L2 / Jira text reaches a Business Ops user only when it passes the plain-language check."""
    if not text:
        return fallback
    from genie_ai import plain_language

    try:
        return text if plain_language.check(text)["ok"] else fallback
    except Exception:  # noqa: BLE001 – no database: be safe, leave it out
        return fallback


def _bt(bot: str, task: str = "") -> str:
    return f"{bot} – {task}" if task else bot


def _team_buttons(key: str = "", console_path: str = "") -> list[tuple[str, str]]:
    return [("Open in Jira", jira_url(key)), ("Open in Genie Pulse console", console_url(console_path))]


# ── bot users ─────────────────────────────────────────────────────────────────────────
def ticket_raised_user(*, key: str, bot: str, task: str, title: str, auto: bool, sla: str, ref: str) -> Mail:
    subject = f"Ticket {key} raised for your {_bt(bot, task)} failure"
    e = Email("user", "info", "Ticket raised", f"Genie support has your ticket {key}",
              preheader=f"{title} – no need to email support.",
              intro=[("Your unattended run failed and could not be fixed automatically, so a ticket was raised for you."
                      if auto else "Thank you – your ticket has been raised with Genie support."), sla],
              steps_title="What happens next",
              steps=["An engineer from Genie support picks it up – you will get an email.",
                     "When it is fixed you will get an email asking you to run the task again."],
              facts={"Bot / task": _bt(bot, task), "Problem": title, "Ticket": key}, ref=ref)
    return subject, e.html()


def added_to_known_issue_user(*, key: str, bot: str, task: str, title: str, ref: str) -> Mail:
    title = _plain(title, "a known problem with the bot")
    subject = f"Known issue {key}: your {_bt(bot, task)} failure was added to it"
    e = Email("user", "known", "Known issue", "You do not need to raise a ticket",
              preheader=f"Genie support is already working on {key}.",
              intro=[f"The failure you reported (“{title}”) is already being handled by Genie support as ticket "
                     f"{key}. Your report has been added to it.", "You will get an email when it is fixed."],
              facts={"Bot / task": _bt(bot, task), "Problem": title, "Ticket": key}, ref=ref)
    return subject, e.html()


def ticket_assigned_user(*, key: str, bot: str, ref: str) -> Mail:
    subject = f"Genie support is working on {key}"
    e = Email("user", "info", "In progress", f"An engineer is working on {key}",
              preheader="You will get an email when it is fixed.",
              intro=[f"An engineer from Genie support has picked up ticket {key} for {bot}.",
                     "You will get an email when it is fixed."], facts={"Bot": bot, "Ticket": key}, ref=ref)
    return subject, e.html()


def fixed_please_rerun_user(*, key: str, bot: str, tasks: list[str], fix_text: str, resolution: str, ref: str) -> Mail:
    subject = f"[Action] Fixed – please rerun {_bt(bot, tasks[0] if len(tasks) == 1 else '')} ({key})"
    e = Email("user", "ok", "Fixed – action needed", "The problem is fixed – please run the task again",
              preheader=f"Genie support fixed {key}. Your next run confirms it.",
              intro=[f"Genie support has fixed {key}" + (f" ({resolution})." if resolution else ".")]
              + ([f"What was done: {_plain(fix_text)}"] if _plain(fix_text) else []),
              steps_title="Please do this now",
              steps=[f"Run {_bt(bot, t)} again from your Bot task list." for t in (tasks or [""])] + [AUTO_REPORT],
              facts={"Ticket": key}, ref=ref)
    return subject, e.html()


def testing_ready_user(*, key: str, bot: str, tasks: list[str], fix_text: str, ref: str) -> Mail:
    subject = f"[Action] Fix ready for testing – please rerun {_bt(bot, tasks[0] if len(tasks) == 1 else '')} ({key})"
    e = Email("user", "ok", "Ready for testing", "A fix is ready – please run the task again",
              preheader=f"Genie support has analysed and fixed {key}. Your next run tells us if it works.",
              intro=[f"Genie support has analysed the problem behind {key} and released a fix."]
              + ([f"What was done: {_plain(fix_text)}"] if _plain(fix_text) else [])
              + ["Your next run tells us whether the fix works – nothing else is needed from you."],
              steps_title="Please do this now",
              steps=[f"Run {_bt(bot, t)} again from your Bot task list." for t in (tasks or [""])] + [AUTO_REPORT],
              facts={"Ticket": key}, ref=ref)
    return subject, e.html()


def testing_reminder_user(*, key: str, bot: str, tasks: list[str], ref: str) -> Mail:
    subject = f"Reminder: please rerun {_bt(bot, tasks[0] if len(tasks) == 1 else '')} to confirm the fix ({key})"
    e = Email("user", "info", "Reminder", "Please run the task once to confirm the fix",
              preheader=f"We are waiting for your run to close {key}.",
              intro=[f"The fix for {key} is being tested. We have not seen a new run from you yet – one run is "
                     "enough to confirm it."],
              steps_title="Please do this when you can",
              steps=[f"Run {_bt(bot, t)} again from your Bot task list." for t in (tasks or [""])] + [AUTO_REPORT],
              facts={"Ticket": key}, ref=ref)
    return subject, e.html()


def testing_failed_user(*, key: str, bot: str, task: str, ref: str) -> Mail:
    subject = f"Still not fixed: {_bt(bot, task)} ({key}) – Genie support has been told"
    e = Email("user", "warn", "Still not fixed", "Your run failed again – Genie support has been told",
              preheader="No need to report it.",
              intro=[f"Your latest {_bt(bot, task)} run failed with the same problem as {key}, so the fix did not "
                     "work for you yet.",
                     "Genie support has been told automatically – you do not need to report it or raise a ticket. "
                     "You will get an email when there is a new fix."],
              facts={"Ticket": key}, ref=ref)
    return subject, e.html()


def known_issue_user(*, key: str, bot: str, task: str, title: str, workaround: str, advice: list[str],
                     ref: str) -> Mail:
    title = _plain(title, "a known problem with the bot")
    workaround = _plain(workaround)
    subject = f"Known issue {key}: {_bt(bot, task)} – {title}"
    steps = ([workaround] if workaround else []) + [x for x in advice if x != workaround][:3]
    e = Email("user", "known", "Known issue", "This is a known issue – no need to raise a ticket",
              preheader=f"Genie support is already working on it ({key}).",
              intro=[f"The failure of your {bot} run is a known issue. Genie support is already working on it as "
                     f"ticket {key} – you do not need to raise a ticket or email support.",
                     "You will get an email when it is fixed."],
              steps_title="Until then" if steps else "", steps=steps,
              facts={"Bot / task": _bt(bot, task), "Problem": title, "Ticket": key}, ref=ref)
    return subject, e.html()


def outage_recovered_user(*, system: str, bot: str, ref: str) -> Mail:
    subject = f"{system} is back – you can run {bot} again"
    e = Email("user", "ok", "System back", f"{system} is working again",
              preheader=f"Your earlier {bot} run failed because {system} was down.",
              intro=[f"Your earlier {bot} run failed because {system} was unavailable. It is working again now."],
              steps_title="Please do this now",
              steps=[f"Run {bot} again from your Bot task list (unless it was already rerun automatically).", AUTO_REPORT],
              ref=ref)
    return subject, e.html()


def outage_updated_user(*, system: str, bot: str, message: str, eta: str, ref: str) -> Mail:
    subject = f"Update: {system}" + (f" – expected back {eta}" if eta else "")
    e = Email("user", "info", "Update", f"{system} is still not working" + (f" – expected back {eta}" if eta else ""),
              preheader=f"Your {bot} run failed because {system} is down.",
              intro=[f"Your {bot} run failed because {system} is not working at the moment. This is not a problem "
                     "with the bot or your PC.", message],
              steps_title="What to do",
              steps=["Nothing to do now – there is no need to raise a ticket.",
                     f"Don't run {bot} again until you get the email saying {system} is back."],
              facts={"Expected back": eta} if eta else None, ref=ref)
    return subject, e.html()


def unattended_result_user(*, bot: str, task: str, title: str, message: str, steps: list[str], rerun: str,
                           write_step: bool, ticket_auto: bool, ref: str, who: str = "") -> Mail:
    subject = f"Your unattended {_bt(bot, task)} run failed: {title}"
    callout = ("warn", "Some records were already created before the failure. Check them before you run the task "
                       "again, so nothing is created twice.") if write_step else None
    e = Email("user", "action", "Action needed", title, preheader=message[:120],
              intro=[message, who, RERUN_TEXT.get(rerun, "")], callout=callout,
              steps_title="How to fix it" if steps else "", steps=list(steps),
              facts={"Bot / task": _bt(bot, task),
                     "Ticket": "raised automatically for Genie support" if ticket_auto else ""}, ref=ref)
    return subject, e.html()


# ── Genie team ────────────────────────────────────────────────────────────────────────
def _incidents(ids: list[int] | None) -> str:
    ids = sorted(ids or [])
    if not ids:
        return ""
    shown = ", ".join(f"#{i}" for i in ids[:10])
    return shown + (f" +{len(ids) - 10} more" if len(ids) > 10 else "") + f" ({len(ids)})"


def new_ticket_team(*, key: str, bot: str, tasks: list[str], title: str, diagnosis: str, runs: int, users: int,
                    first_seen: str, console_path: str, urgent: bool = False, requested_by: str = "",
                    regression_of: str = "", known_issue: str = "", record: dict | None = None,
                    incident_ids: list[int] | None = None) -> Mail:
    if record:  # raised by L2 after every affected user reran OK – nothing is failing now
        subject = f"Ticket for the record {key}: {known_issue} – {bot} (resolved by L1 resolution)"
        e = Email("team", "ok", "Resolved – ticket for the record",
                  f"{known_issue} · {len(incident_ids or []) or runs} incident(s) resolved by L1 resolution",
                  preheader=f"All {record.get('users', users)} user(s) reran OK · review and close",
                  intro=[f"Every affected user ({record.get('users', users)}) reran the task successfully after the L1 "
                         "advice – nothing is failing now. L2 raised this ticket to record the issue."],
                  steps_title="Please do this",
                  steps=[f"Review {key} – L2 RCA and L2 Resolution are not required (marked so in the ticket).",
                         f"Move {key} to Done in Jira – users are not emailed again."],
                  tiles=[("Users OK", f"{record.get('users', users)}/{record.get('users', users)}"),
                         ("Failed runs before", str(runs)), ("Tasks", str(len(tasks) or 1)), ("First seen", first_seen)],
                  facts={"Ticket": key, "Known issue": known_issue, "Incidents": _incidents(incident_ids),
                         "Bot": bot, "Tasks": ", ".join(tasks[:5]), "Problem": title, "Diagnosis": diagnosis},
                  buttons=_team_buttons(key, console_path), ref=key)
        return subject, e.html()
    if regression_of:
        subject = f"Regression {key} (of {regression_of}): {bot}: {title}"
    else:
        subject = f"{'[URGENT] ' if urgent else ''}New Genie ticket {key}: {bot} – {title}"
    e = Email("team", "bad" if (urgent or regression_of) else "action",
              "Regression" if regression_of else ("Urgent ticket" if urgent else "New ticket"), title,
              preheader=f"{diagnosis} · {users} user(s) · {runs} run(s)",
              intro=[(f"A fix released for {regression_of} has failed again." if regression_of else
                      "A Genie bot failure needs Genie L2 support.") + (" Marked URGENT by the user." if urgent else "")],
              tiles=[("Users", str(users)), ("Runs", str(runs)), ("Tasks", str(len(tasks) or 1)),
                     ("First seen", first_seen)],
              facts={"Ticket": key, "Bot": bot, "Tasks": ", ".join(tasks[:5]), "Diagnosis": diagnosis,
                     "Known issue": known_issue, "Requested by": requested_by},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def users_added_team(*, key: str, bot: str, added: list[tuple[int, str]], listed: int, counted: int,
                     runs: int, console_path: str) -> Mail:
    """Users clicked "Add me" on an open ticket (combined: one e-mail per ticket per 10 minutes). Counts only."""
    n = len(added)
    tasks = sorted({t for _, t in added if t})
    subject = f"{n} user(s) added to {key} – {bot}" + (f" · {tasks[0]}" if len(tasks) == 1 else "")
    e = Email("team", "info", "Users added", f"{n} more user(s) on {key}",
              preheader=f"{listed} user(s) on the ticket · {counted} more hit it without asking",
              intro=[f"{n} user(s) clicked Add me in GenieGuard. They are now listed in Users Affected and get the "
                     "e-mails about this ticket."],
              tiles=[("Added now", str(n)), ("On the ticket", str(listed)), ("Also hit it", str(counted)),
                     ("Failed runs", str(runs))],
              facts={"Ticket": key, "Bot": bot, "Tasks": ", ".join(tasks[:5]) or "–",
                     "Added (incidents)": _incidents([i for i, _ in added])},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def ticket_fixed_team(*, key: str, bot: str, title: str, resolution: str, fix_text: str, users: int,
                      console_path: str) -> Mail:
    subject = f"Fixed {key} – {users} user(s) asked to rerun" + (f": {bot}: {title}" if title else "")
    e = Email("team", "ok", "Fix released", f"{key} moved to Done", preheader=f"{users} user(s) asked to rerun.",
              intro=["Every affected user was asked to run the task again; their next run confirms the fix. "
                     "If the same error comes back you will get a regression alert."],
              tiles=[("Users asked to rerun", str(users)), ("Resolution", resolution or "–")],
              facts={"Ticket": key, "Bot": bot, "Problem": title, "Fix": fix_text},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def testing_started_team(*, key: str, bot: str, title: str, fix_text: str, users: int, round_no: int,
                         console_path: str) -> Mail:
    subject = f"In Testing {key} – {users} user(s) asked to rerun" + (f": {bot}: {title}" if title else "")
    e = Email("team", "info", "In testing", f"{key} is in testing" + (f" (round {round_no})" if round_no > 1 else ""),
              preheader=f"{users} user(s) asked to rerun. You get an email when all pass or one fails.",
              intro=["Every affected user was asked to run the task again (one email each). Genie Pulse follows "
                     "their reruns and tells you when all of them pass – then move the ticket to Done – or as soon "
                     "as one fails."],
              tiles=[("Users asked to rerun", str(users)), ("Round", str(round_no))],
              facts={"Ticket": key, "Bot": bot, "Problem": title, "L2 Resolution": fix_text},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def testing_passed_team(*, key: str, bot: str, title: str, users: int, ok: int, runs: int, tasks: int,
                        started: str, console_path: str) -> Mail:
    subject = f"[Action] All reruns passed – move {key} to Done ({bot}: {title})"
    e = Email("team", "ok", "Ready to close", f"All {users} user(s) passed – please move {key} to Done",
              preheader="Genie Pulse does not change the ticket status – close it in Jira.",
              intro=["Every affected user has run the task again without the error since the fix went into testing."],
              steps_title="Please do this", steps=[f"Move {key} to Done in Jira (resolution Fixed)."],
              tiles=[("Users passed", f"{ok}/{users}"), ("Clean reruns", str(runs)), ("Tasks", str(tasks))],
              facts={"Ticket": key, "Bot": bot, "Problem": title, "In testing since": started},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def reruns_ok_team(*, key: str, bot: str, title: str, users: int, runs: int, tasks: int, has_ticket: bool,
                   l1_title: str, console_path: str, ki_ref: str = "", incident_ids: list[int] | None = None,
                   intermittent: bool = False) -> Mail:
    ki_ref = ki_ref or key
    if has_ticket and intermittent:
        subject = f"[Action] Looks intermittent – {key}: every affected user recovered without a fix ({ki_ref} – {bot})"
        e = Email("team", "ok", "Looks intermittent",
                  f"{ki_ref} · {key} – every affected user ran the task OK without a fix",
                  preheader="No new failure for 2 business days. Close it as intermittent or keep it open.",
                  intro=["Every affected user has run the task again successfully while the ticket was still open and no "
                         "fix had been released, and nothing has failed since for 2 business days."],
                  steps_title="Please decide in Genie Pulse",
                  steps=[f"Close as intermittent – Genie Pulse adds a comment; then move {key} to Done in Jira.",
                         "Keep open – if L2 is still working on a fix. You are told again only if it fails again."],
                  tiles=[("Users recovered", f"{users}/{users}"), ("Failed runs before", str(runs)), ("Tasks", str(tasks))],
                  facts={"Known issue": ki_ref, "Ticket": key, "Incidents": _incidents(incident_ids), "Bot": bot,
                         "Problem": title},
                  buttons=_team_buttons(key, console_path), ref=key)
        return subject, e.html()
    if has_ticket:
        subject = f"[Action] All reruns passed – move {key} to Done ({ki_ref} – {bot})"
        steps = [f"Review {key} (fill L2 RCA / L2 Resolution if needed).", f"Move {key} to Done in Jira."]
        pre = "Genie Pulse does not change the ticket status – close it in Jira."
    else:
        subject = f"[Action] Resolved by L1 resolution – {ki_ref} ({bot}) – close or raise a ticket"
        steps = ["Open the known issue in Genie Pulse.", "Close it (no ticket needed), or",
                 "raise a Jira ticket for the record – e.g. a repeat user-side problem the bot should handle."]
        pre = "No Jira ticket exists yet – you decide whether one is needed."
    e = Email("team", "ok", "All reruns passed",
              f"{ki_ref} · {len(incident_ids or []) or runs} incident(s) – every affected user reran OK",
              preheader=pre,
              intro=["Every affected user has run the task again without the error after the L1 resolution."
                     + (f" L1 resolution given: “{l1_title}”." if l1_title else "")],
              steps_title="Please decide", steps=steps,
              tiles=[("Users OK", f"{users}/{users}"), ("Failed runs before", str(runs)), ("Tasks", str(tasks))],
              facts={"Known issue": ki_ref, "Ticket": key if has_ticket else "", "Incidents": _incidents(incident_ids),
                     "Bot": bot, "Problem": title},
              buttons=_team_buttons(key if has_ticket else "", console_path), ref=key)
    return subject, e.html()


def incident_rerun_ok_team(*, inc_id: int, bot: str, task: str, title: str, category: str, case: str, key: str,
                           proof: bool, console_path: str) -> Mail:
    ref = f"INC-{inc_id}"
    if case == "jira":
        subject = f"[Action] Looks intermittent – {key}: the user recovered without a fix ({ref} – {bot})"
        steps = [f"Review {key}: the user ran the task OK while the ticket was open and nothing has failed since "
                 "for 2 business days.", f"If it is intermittent, move {key} to Done in Jira – the user is not emailed "
                 "again. Otherwise keep it open."]
        lead = f"{ref} · {key} – recovered without a fix"
    else:
        subject = f"Rerun OK after the L1 resolution – {ref} ({bot}{' – ' + task if task else ''})"
        steps = (["The user's ticket request was marked “not needed” – no Jira ticket was raised."] if case == "request"
                 else []) + ["No action needed. If you still want a Jira ticket (e.g. a repeat problem the bot should "
                             "handle itself), raise it from the incident page in the console."]
        lead = f"{ref} – rerun OK after the L1 resolution"
    e = Email("team", "ok", "Resolved by the L1 resolution", lead,
              preheader="The user ran the task again without the error.",
              intro=["The user ran the task again without the error after the L1 resolution."
                     + ("" if proof else " (The user may not have seen the L1 resolution – test or shadow mode – so it is "
                                         "not counted as proof of the answer.)")],
              steps_title="Next", steps=steps,
              facts={"Incident": ref, "Ticket": key, "Bot": bot, "Task": task, "Problem": title, "Diagnosis": category},
              buttons=_team_buttons(key, console_path), ref=key or ref)
    return subject, e.html()


def reruns_reverted_team(*, key: str, bot: str, title: str, console_path: str) -> Mail:
    subject = f"Came back before closing: {key} ({bot}: {title})"
    e = Email("team", "warn", "Failed again", "The error came back before the issue was closed",
              preheader="It is open again – no need to close it yet.",
              intro=["After every affected user had rerun OK, the same error was seen again. The known issue is back "
                     "to its previous status."],
              steps_title="Next", steps=["Check the new run on the known issue page."],
              facts={"Known issue": key, "Bot": bot, "Problem": title},
              buttons=_team_buttons("", console_path), ref=key)
    return subject, e.html()


def testing_failed_team(*, key: str, bot: str, title: str, task: str, failed: int, ok: int, waiting: int,
                        console_path: str) -> Mail:
    subject = f"Fix failed in testing: {key} – {bot}: {title}"
    e = Email("team", "bad", "Testing failed", f"A rerun failed while {key} is in testing",
              preheader="The ticket stays in In Testing – move it back when you rework the fix.",
              intro=[f"A user's {_bt(bot, task)} rerun failed with the same error after the fix went into testing. "
                     "The user was told that support knows. The ticket status is not changed."],
              steps_title="Please decide",
              steps=["Move the ticket back (e.g. In Progress) and rework the fix – the next In Testing starts a new "
                     "round with new rerun emails, or", "close it in Jira if the failure is accepted."],
              tiles=[("Failed", str(failed)), ("Passed", str(ok)), ("Still waiting", str(waiting))],
              facts={"Ticket": key, "Bot": bot, "Problem": title},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def testing_overdue_team(*, key: str, bot: str, title: str, ok: int, waiting: int, users: int, days: int,
                         console_path: str) -> Mail:
    subject = f"[Action] {key} in testing for {days} business days – {waiting} user(s) have not rerun"
    e = Email("team", "warn", "Waiting for reruns", f"{waiting} of {users} user(s) have not rerun yet",
              preheader="Close the ticket by hand if you are satisfied.",
              intro=[f"{key} has been in testing for {days} business days. Users who had not rerun got one reminder. "
                     "No rerun has failed."],
              steps_title="Please decide",
              steps=[f"Move {key} to Done in Jira if the passed reruns are enough, or", "wait for more reruns."],
              tiles=[("Passed", f"{ok}/{users}"), ("Not rerun", str(waiting))],
              facts={"Ticket": key, "Bot": bot, "Problem": title},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def closed_not_fixed_team(*, key: str, bot: str, title: str, resolution: str, users: int, console_path: str) -> Mail:
    subject = f"Closed without a fix: {key} ('{resolution}') – {bot}: {title}"
    e = Email("team", "warn", "Decision needed", f"{key} was closed as “{resolution}”",
              preheader="Users were NOT told it is fixed.",
              intro=["The Jira ticket was closed without a fix, so the affected users were NOT told it is fixed."],
              steps_title="Decide in the Genie Pulse console",
              steps=["Reopen the ticket, or", "raise a new ticket linked to it, or", "close the known issue."],
              tiles=[("Users affected", str(users))], facts={"Ticket": key, "Bot": bot, "Problem": title},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def regression_team(*, key: str, bot: str, title: str, users: int, console_path: str) -> Mail:
    subject = f"Regression: {key} is back – {bot}: {title}"
    e = Email("team", "bad", "Regression", "A fixed known issue has failed again",
              preheader="Users are not told it is known until you decide.",
              intro=["A known issue that was marked fixed has failed again. Users are NOT told it is known yet."],
              steps_title="Decide in the Genie Pulse console",
              steps=["Reopen the existing ticket, or", "raise a new ticket linked to it."],
              tiles=[("Users affected so far", str(users))], facts={"Ticket": key, "Bot": bot, "Problem": title},
              buttons=_team_buttons(key, console_path), ref=key)
    return subject, e.html()


def outage_opened_team(*, system: str, detected_by: str, owner_team: str, runs: int, ref: str) -> Mail:
    subject = f"Outage: {system} appears to be down (Genie bots affected)"
    e = Email("team", "bad", "Outage", f"{system} appears to be down",
              preheader="Users are told to wait; no bot tickets are raised for these failures.",
              intro=[f"Genie bot runs are failing because {system} seems unavailable.",
                     "Users are told to wait and no bot tickets are raised for these failures. Safe runs are rerun "
                     "when the outage is marked as recovered."],
              tiles=[("Failed runs so far", str(runs))],
              facts={"Detected by": detected_by, "Owner team": owner_team},
              buttons=[("Systems & outages", console_url("/outages"))], ref=ref)
    return subject, e.html()


def outage_recovered_team(*, system: str, runs: int, ref: str) -> Mail:
    subject = f"Recovered: {system}"
    e = Email("team", "ok", "Recovered", f"{system} is back", preheader=f"{runs} bot runs were affected.",
              intro=[f"{system} was marked as recovered. The users of the affected runs have been told."],
              tiles=[("Runs affected", str(runs))], buttons=[("Systems & outages", console_url("/outages"))], ref=ref)
    return subject, e.html()


def unattended_result_team(*, bot: str, task: str, title: str, diagnosis: str, owner: str, ticket_auto: bool,
                           console_path: str, ref: str) -> Mail:
    subject = f"Unattended {_bt(bot, task)} run failed: {title}"
    e = Email("team", "action", "Unattended failure", title, preheader=diagnosis,
              intro=["An unattended bot run failed. The user was sent the fix steps."],
              facts={"Bot / task": _bt(bot, task), "Diagnosis": diagnosis, "Who should act": owner,
                     "Ticket": "raised automatically" if ticket_auto else ""},
              buttons=[("Open in Genie Pulse console", console_url(console_path))], ref=ref)
    return subject, e.html()


# ── gallery ───────────────────────────────────────────────────────────────────────────
def samples() -> list[dict]:
    """Every email with made-up data, for Admin → Integrations → Email templates."""
    k, bot, task = "GIAT-77", "IM", "DMDS Bond Set-up"
    title = "Bot could not click the Save button"
    out = [
        ("known_issue_user", "user", known_issue_user(key=k, bot=bot, task=task, title=title,
                                                      workaround="Close ICON and open it again before the run.",
                                                      advice=["Rerun the task"], ref="Incident #12")),
        ("known_issue_resolved", "user", fixed_please_rerun_user(key=k, bot=bot, tasks=[task],
                                                                 fix_text="Bot 2.4.1 waits for the Save button.",
                                                                 resolution="Fixed", ref=k)),
        ("ticket_raised", "user", ticket_raised_user(key="GIAT-78", bot=bot, task=task, title=title, auto=False,
                                                     sla="Genie L2 support will pick it up within 1 business day.",
                                                     ref="Incident #13")),
        ("ticket_assigned", "user", ticket_assigned_user(key="GIAT-78", bot=bot, ref="GIAT-78")),
        ("unattended_result", "user", unattended_result_user(
            bot=bot, task=task, title="The input file is open in Excel",
            message="The bot could not read the input file because it is open in Excel.",
            steps=["Close the file in Excel.", "Run the task again."], rerun="after_user_fix", write_step=True,
            ticket_auto=False, ref="Incident #14")),
        ("outage_recovered", "user", outage_recovered_user(system="ICON", bot=bot, ref="Outage #3")),
        ("ticket_l2", "team", new_ticket_team(key=k, bot=bot, tasks=[task, "Fidessa GBM"], title=title,
                                              diagnosis="Bot defect", runs=9, users=4, first_seen="12 Dec",
                                              console_path="/incidents/known/12", known_issue="KI-12")),
        ("known_issue_resolved_l2", "team", ticket_fixed_team(key=k, bot=bot, title=title, resolution="Fixed",
                                                              fix_text="Bot 2.4.1 waits for the Save button.",
                                                              users=4, console_path="/incidents/known/12")),
        ("ki_testing", "user", testing_ready_user(key=k, bot=bot, tasks=[task],
                                                  fix_text="Bot 2.4.1 waits for the Save button.", ref=k)),
        ("ki_testing_reminder", "user", testing_reminder_user(key=k, bot=bot, tasks=[task], ref=k)),
        ("ki_testing_failed_user", "user", testing_failed_user(key=k, bot=bot, task=task, ref=k)),
        ("ki_testing_l2", "team", testing_started_team(key=k, bot=bot, title=title, users=4, round_no=1,
                                                       fix_text="Bot 2.4.1 waits for the Save button.",
                                                       console_path="/incidents/known/12")),
        ("ki_testing_passed", "team", testing_passed_team(key=k, bot=bot, title=title, users=4, ok=4, runs=6, tasks=2,
                                                          started="16 Dec 2026", console_path="/incidents/known/12")),
        ("ki_testing_failed", "team", testing_failed_team(key=k, bot=bot, title=title, task=task, failed=1, ok=2,
                                                          waiting=1, console_path="/incidents/known/12")),
        ("ki_testing_overdue", "team", testing_overdue_team(key=k, bot=bot, title=title, ok=3, waiting=1, users=4,
                                                            days=2, console_path="/incidents/known/12")),
        ("known_issue_not_fixed", "team", closed_not_fixed_team(key=k, bot=bot, title=title, resolution="Won't Do",
                                                                users=4, console_path="/incidents/known/12")),
        ("known_issue_reruns_ok", "team", reruns_ok_team(key="KI-12", bot=bot, title=title, users=4, runs=7, tasks=2,
                                                         has_ticket=False, l1_title="Close the input workbook and rerun",
                                                         console_path="/incidents/known/12", ki_ref="KI-12",
                                                         incident_ids=[41, 42, 45, 47, 48, 50, 51])),
        ("incident_rerun_ok", "team", incident_rerun_ok_team(inc_id=45, bot=bot, task=task, title=title,
                                                             category="User's PC", case="none", key="", proof=True,
                                                             console_path="/incidents/45")),
        ("known_issue_regression", "team", regression_team(key=k, bot=bot, title=title, users=2,
                                                           console_path="/incidents/known/12")),
        ("outage_opened", "team", outage_opened_team(system="ICON", detected_by="3 failures in 10 minutes",
                                                     owner_team="ICON support", runs=3, ref="Outage #3")),
        ("unattended_l2", "team", unattended_result_team(bot=bot, task=task, title="The input file is open in Excel",
                                                         diagnosis="Data / input", owner="User", ticket_auto=False,
                                                         console_path="/incidents/14", ref="Incident #14")),
    ]
    return [{"kind": kind, "audience": aud, "subject": subj, "html": html} for kind, aud, (subj, html) in out]
