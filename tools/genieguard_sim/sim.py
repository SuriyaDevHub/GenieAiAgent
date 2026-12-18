"""GenieGuard simulator – plays the user's PC (bot run + GenieGuard + its window) against Genie Pulse through S3.

Run it from the backend folder, with the service's .env (DEV or UAT only):

    cd backend
    .venv\\Scripts\\python ..\\tools\\genieguard_sim\\sim.py list
    .venv\\Scripts\\python ..\\tools\\genieguard_sim\\sim.py run 2
    .venv\\Scripts\\python ..\\tools\\genieguard_sim\\sim.py demo

See tools/genieguard_sim/README.md and docs/POC_DEMO.md.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent.parent / "backend"
sys.path[:0] = [str(HERE), str(BACKEND / "src")]
if not Path(".env").exists() and (BACKEND / ".env").exists():  # the service's settings are read from backend/.env
    os.chdir(BACKEND)

import scenarios as sc  # noqa: E402

try:  # Windows consoles default to a code page without ▶ ✓ ⇧
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def cmd_list(_args) -> None:
    for s in sc.SCENARIOS:
        users = ", ".join(s.users) if len(s.users) <= 3 else f"{s.users[0]} … {s.users[-1]} ({len(s.users)} users)"
        print(f"{s.id:>2}  {s.key:<13} {s.title}")
        print(f"    {s.shows}")
        print(f"    task: {s.task} · users: {users} · default --auto action: {s.action}"
              + (" · unattended" if s.mode == "unattended" else ""))


def guard(args):
    from guard import Guard

    return Guard(interactive=not args.auto, poll_here=True if args.poll_here else None, hang_s=args.hang,
                 speed=args.speed, ignore_shadow=args.ignore_shadow)


def cmd_run(args) -> None:
    s = sc.find(args.scenario)
    g = guard(args)
    users = [args.user] if args.user else s.users
    print(f"\n■ Scenario {s.id} – {s.title}\n  {s.shows}")
    for n, u in enumerate(users):
        # the first user sees the window; the others answer with the scenario's default (as other users would)
        g.play(s, u, action=args.action, rerun=args.rerun, mode=args.mode,
               popup=None if n == 0 else False, check_systems=not args.no_preflight)
    print(f"\n  Look in the console: {s.hint}\n")


def cmd_rerun(args) -> None:
    guard(args).rerun_last(args.user, args.task, args.result, args.mode)


def cmd_fixes(args) -> None:
    guard(args).check_fixes([args.user] if args.user else None, args.result)


def cmd_cleanup(args) -> None:
    out = guard(args).cleanup()
    print(f"Deleted {out['deleted']} simulator file(s) from S3.")
    if out["not_deleted"]:
        print("Your storage connector cannot delete – remove these by hand:")
        for k in out["not_deleted"]:
            print("  ", k)


STORY = [
    (1, None, "A normal run: GenieGuard watches, nothing goes wrong, nothing is uploaded."),
    (2, None, "Excel input file left open. A rule answers in seconds; the user closes Excel and reruns."),
    (3, None, "Bad input data: the run finishes, one item fails, data warnings explain why."),
    (4, None, "The Pricing API is down for 4 users at once. Genie Pulse spots the outage: not a bot problem."),
    ("pause", None, "Systems & outages → Pricing API → close the outage when you have shown it. Then press Enter."),
    (5, None, "The same bot defect hits 3 users in 2 tasks. Genie Pulse groups them into one known issue."),
    ("pause", None, "Known issues → confirm the issue → Raise Jira. In Jira, fill in L2 RCA / L2 Resolution and move "
                    "the ticket to In Testing. Wait until the next Jira check (or click Check Jira now). Press Enter."),
    ("rerun-ki", None, "GenieGuard sees 'A fix is ready' for each affected user, who reruns: every rerun works – "
                       "the team is told to move the ticket to Done."),
    ("pause", None, "Move the Jira ticket to Done (Genie Pulse never changes ticket statuses). Press Enter."),
    (6, None, "The same defect comes back after Done: a regression, the Genie team is alerted."),
    (7, None, "The bot hangs on a Fidessa screen. GenieGuard stops it after 30 seconds of silence."),
    (8, "botlog", "A code warning in a catch block; the run still completes. It goes through the bot log folder."),
    (9, None, "A new error no rule knows: the AI suggests an answer and L2 reviews it."),
    (10, None, "The user reruns but it fails again: the incident comes back to L2."),
    (11, None, "An unattended overnight run fails: no window, a ticket is requested automatically."),
]


def cmd_demo(args) -> None:
    g = guard(args)
    print("\nGenie Pulse POC – end-to-end demo with the GenieGuard simulator")
    print("Keep the console open on Home or My Work. Each step says where to look.\n")
    for step, mode, text in STORY:
        if args.only and str(step) not in args.only.split(","):
            continue
        if step == "pause":
            print(f"\n⏸  {text}")
            if not args.no_pause:
                input()
            continue
        if step == "rerun-ki":
            print(f"\n■ {text}")
            g.check_fixes(sc.BY_KEY["bot-defect"].users)
            continue
        s = sc.find(step)
        print(f"\n■ Step {s.id} – {s.title}\n  {text}")
        for n, u in enumerate(s.users):
            g.play(s, u, mode=mode or "guard", popup=None if n == 0 else False,
                   check_systems=s.key != "outage")
        print(f"  Look in the console: {s.hint}")
        if not args.no_pause:
            input("  Press Enter for the next step… ")
    print("\nDemo finished. 'sim.py cleanup' removes the simulator's files from S3.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sim.py", description="GenieGuard simulator for the Genie Pulse POC (DEV/UAT)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp) -> None:
        sp.add_argument("--auto", action="store_true", help="no window: answer with the scenario's default action")
        sp.add_argument("--poll-here", action="store_true",
                        help="poll Genie Pulse's intake from the simulator (when the service's poller is off)")
        sp.add_argument("--hang", type=int, default=30, help="seconds of log silence before GenieGuard stops the bot")
        sp.add_argument("--speed", type=float, default=0.25, help="seconds between log lines")
        sp.add_argument("--ignore-shadow", action="store_true", help="show the window even in shadow mode")

    sub.add_parser("list", help="list the scenarios").set_defaults(fn=cmd_list)
    r = sub.add_parser("run", help="run one scenario")
    r.add_argument("scenario", help="number or name, e.g. 2 or file-locked")
    r.add_argument("--user", help="one employee number instead of the scenario's users")
    r.add_argument("--mode", choices=["guard", "botlog"], default="guard",
                   help="guard = GenieGuard upload (default); botlog = write to BOT_LOG/IM_SIM/")
    r.add_argument("--action", choices=["rerun-ok", "rerun-fail", "ticket", "close"], help="with --auto")
    r.add_argument("--rerun", choices=["ok", "fail"], help="what the rerun does (default: from the scenario)")
    r.add_argument("--no-preflight", action="store_true", help="start even if a system is marked down")
    common(r)
    r.set_defaults(fn=cmd_run)
    rr = sub.add_parser("rerun", help="rerun a user's last failed run (e.g. after L2 moved the ticket to In Testing)")
    rr.add_argument("--user", required=True)
    rr.add_argument("--task")
    rr.add_argument("--result", choices=["ok", "fail"], default="ok")
    rr.add_argument("--mode", choices=["guard", "botlog"], default="guard")
    common(rr)
    rr.set_defaults(fn=cmd_rerun)
    f = sub.add_parser("fixes", help="GenieGuard checks for fixes: rerun the runs whose ticket is In Testing or Done")
    f.add_argument("--user", help="one employee number (default: every user the simulator played)")
    f.add_argument("--result", choices=["ok", "fail"], default="ok")
    common(f)
    f.set_defaults(fn=cmd_fixes)
    d = sub.add_parser("demo", help="the whole POC story, step by step")
    d.add_argument("--no-pause", action="store_true", help="don't wait for Enter between steps")
    d.add_argument("--only", help="comma-separated steps to run, e.g. 2,5,rerun-ki")
    common(d)
    d.set_defaults(fn=cmd_demo)
    c = sub.add_parser("cleanup", help="delete the files the simulator wrote to S3")
    common(c)
    c.set_defaults(fn=cmd_cleanup)
    args = p.parse_args(argv)
    try:
        args.fn(args)
    except Exception as e:  # noqa: BLE001 – a readable message instead of a stack trace
        from guard import SimError

        if isinstance(e, (SimError, KeyError)):
            print(f"✗ {e}")
            return 2
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
