"""Test controls – the presenter's panel (TestControls.bat).

Arm a scenario for a user and task: their NEXT runs run into it, until you change it. The bot and GenieGuard show only
what a real user would see – the scenario's name never appears on their screens. Stories arm several things at once
and tell you what to click next. The bottom list shows the runs on this PC as they happen.

Nothing goes over the network for a failure: an API failure happens inside the bot, exactly as the .NET call fails.
"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

ALL_USERS, ALL_TASKS = "All users", "All tasks"
STEPS = {"At the ICON login": "login", "At the Pricing API call": "pricing", "While creating ICON records": "icon"}


def load_users() -> list[dict]:
    """Test users and their tasks from Genie Pulse (the key the Genie Bot window saved), else the folders on this PC."""
    s, keyf = common.settings(), common.ROOT / ".simkey"
    try:
        key = keyf.read_text("utf-8").strip() if keyf.exists() else ""
        if key:
            return common.hello(s["pulse_url"], key)["users"]
    except common.PulseError:
        pass
    users = []
    for d in sorted(common.ROOT.glob("452*")):
        tasks = [{"bot": b.name, "task": t.name} for b in (d / "Tasks").glob("*") for t in b.glob("*") if t.is_dir()]
        users.append({"user": d.name, "name": d.name, "tasks": tasks})
    return users


class Controls:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Genie Bot – Test controls (presenter only)")
        self.root.geometry("1220x800")
        self.users = load_users()
        self.picked = tk.StringVar(value="clean")

        head = tk.Frame(self.root, padx=14, pady=10)
        head.pack(fill="x")
        tk.Label(head, text="Test controls", font=("Segoe UI", 15, "bold")).pack(anchor="w")
        tk.Label(head, fg="#555", justify="left", text="Pick who and which task, pick what their next runs run into, "
                 "and Arm. It stays until you change it. Users only see what a real user would see.").pack(anchor="w")

        self.runs_panel()  # packed first at the bottom, so it always stays visible
        body = tk.Frame(self.root, padx=14)
        body.pack(fill="both", expand=True)
        self.who_panel(body)
        self.armed_panel(body)
        self.cards_panel(body)
        self.refresh_armed()
        self.refresh_runs()

    # ── left: who and which task ──────────────────────────────────────────────────────────────────
    def who_panel(self, body: tk.Frame) -> None:
        f = tk.LabelFrame(body, text=" Who ", padx=10, pady=8)
        f.pack(side="left", fill="y", padx=(0, 10))
        tk.Label(f, text="User").pack(anchor="w")
        self.who = ttk.Combobox(f, state="readonly", width=24,
                                values=[ALL_USERS] + [f"{u['user']} · {u.get('name', '')}" for u in self.users])
        self.who.current(0)
        self.who.pack(anchor="w")
        self.who.bind("<<ComboboxSelected>>", lambda _e: self.fill_tasks())
        tk.Label(f, text="Task").pack(anchor="w", pady=(10, 0))
        self.what = ttk.Combobox(f, state="readonly", width=24)
        self.what.pack(anchor="w")
        self.fill_tasks()
        ttk.Button(f, text="Reload users", command=self.reload_users).pack(anchor="w", pady=(14, 0))
        tk.Label(f, text="Users and tasks come from the\nworkbench (test users 452xxxx).", fg="#777",
                 justify="left").pack(anchor="w", pady=6)

    def reload_users(self) -> None:
        self.users = load_users()
        self.who["values"] = [ALL_USERS] + [f"{u['user']} · {u.get('name', '')}" for u in self.users]
        self.who.current(0)
        self.fill_tasks()

    def target_user(self) -> str:
        v = self.who.get()
        return "*" if v == ALL_USERS else v.split(" · ")[0]

    def target_task(self) -> str:
        v = self.what.get()
        return "*" if v in ("", ALL_TASKS) else v

    def fill_tasks(self) -> None:
        u = self.target_user()
        tasks: list[str] = []
        for x in self.users:
            if u in ("*", x["user"]):
                tasks += [f"{t['bot']} · {t['task']}" for t in x.get("tasks", []) if f"{t['bot']} · {t['task']}" not in tasks]
        self.what["values"] = [ALL_TASKS] + tasks
        self.what.current(0)

    # ── middle: scenario cards ────────────────────────────────────────────────────────────────────
    def cards_panel(self, body: tk.Frame) -> None:
        outer = tk.LabelFrame(body, text=" What the next runs run into ", padx=8, pady=6)
        outer.pack(side="left", fill="both", expand=True)
        canvas = tk.Canvas(outer, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas)
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win, width=e.width))  # cards follow the panel width
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        group = ""
        for sid, sc in common.SCENARIOS.items():
            if sc["group"] != group:
                group = sc["group"]
                tk.Label(inner, text=group.upper(), fg="#0f6cbd", font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(8, 0))
            card = tk.Frame(inner, bd=1, relief="solid", padx=8, pady=4)
            card.pack(fill="x", pady=2)
            tk.Radiobutton(card, text=sc["title"], value=sid, variable=self.picked,
                           font=("Segoe UI", 10, "bold")).pack(anchor="w")
            tk.Label(card, text=f"Bot: {sc['does']}", wraplength=320, justify="left").pack(anchor="w", padx=22)
            tk.Label(card, text=f"Genie Pulse: {sc['expect']}", wraplength=320, justify="left",
                     fg="#555").pack(anchor="w", padx=22)
            if sid == "frozen":
                self.step = ttk.Combobox(card, state="readonly", width=28, values=list(STEPS))
                self.step.current(2)
                self.step.pack(anchor="w", padx=22, pady=2)

    # ── right: armed now + stories ────────────────────────────────────────────────────────────────
    def armed_panel(self, body: tk.Frame) -> None:
        f = tk.Frame(body, width=380)
        f.pack(side="right", fill="y", padx=(10, 0))
        ttk.Button(f, text="Arm for the next runs  →", command=self.do_arm).pack(fill="x")
        box = tk.LabelFrame(f, text=" Armed now (until you change it) ", padx=8, pady=6)
        box.pack(fill="x", pady=8)
        self.armed_list = tk.Listbox(box, height=7, width=54)
        self.armed_list.pack(fill="x")
        b = tk.Frame(box)
        b.pack(fill="x", pady=(4, 0))
        ttk.Button(b, text="Clear selected", command=self.clear_selected).pack(side="left")
        ttk.Button(b, text="Everything clean", command=self.clear_all).pack(side="left", padx=6)

        st = tk.LabelFrame(f, text=" Stories ", padx=8, pady=6)
        st.pack(fill="both", expand=True)
        for title in STORIES:
            ttk.Button(st, text=title, command=lambda t=title: self.story(t)).pack(fill="x", pady=1)
        self.story_text = tk.Label(st, text="Pick a story: it arms the scenarios and tells you what to click next.",
                                   wraplength=350, justify="left", fg="#333", anchor="w")
        self.story_text.pack(anchor="w", fill="x", pady=6)
        self.story_next = ttk.Button(st, text="", command=lambda: None)

    def do_arm(self) -> None:
        sid = self.picked.get()
        step = STEPS.get(self.step.get(), "icon") if sid == "frozen" else ""
        common.arm(self.target_user(), self.target_task(), sid, step)
        self.refresh_armed()

    def refresh_armed(self) -> None:
        self.armed_list.delete(0, "end")
        self.rows = common.armed()
        for r in self.rows:
            who = "All users" if r["user"] == "*" else r["user"]
            what = "all tasks" if r["task"] == "*" else r["task"]
            step = f" ({next((k for k, v in STEPS.items() if v == r.get('step')), '')})" if r.get("step") else ""
            self.armed_list.insert("end", f"{who} · {what} → {common.SCENARIOS[r['scenario']]['title']}{step}")
        if not self.rows:
            self.armed_list.insert("end", "Nothing armed – every run is clean.")

    def clear_selected(self) -> None:
        sel = self.armed_list.curselection()
        if sel and self.rows:
            common.save_armed([r for i, r in enumerate(self.rows) if i != sel[0]])
            self.refresh_armed()

    def clear_all(self) -> None:
        common.save_armed([])
        self.refresh_armed()

    def story(self, title: str) -> None:
        arm_now, steps, next_label, next_fn = STORIES[title](self)
        arm_now()
        self.refresh_armed()
        self.story_text.config(text=steps)
        self.story_next.pack_forget()
        if next_label:
            def go():
                next_fn()
                self.refresh_armed()
                self.story_next.pack_forget()
            self.story_next.config(text=next_label, command=go)
            self.story_next.pack(anchor="w")

    # ── bottom: runs on this PC ───────────────────────────────────────────────────────────────────
    def runs_panel(self) -> None:
        f = tk.LabelFrame(self.root, text=" Runs on this PC (latest first) ", padx=8, pady=6)
        f.pack(fill="x", side="bottom", padx=14, pady=10)
        self.runs = tk.Listbox(f, height=6, font=("Consolas", 9))
        self.runs.pack(fill="x")

    def refresh_runs(self) -> None:
        self.runs.delete(0, "end")
        for r in common.recent_runs(12):
            when = r.get("at", "")[11:19]
            guard = "GenieGuard" if r.get("guard", True) else "no GenieGuard"
            extra = " · counted as the rerun" if r.get("counted_as_rerun") else ""
            answer = f" · answer: {r['answer']}" if r.get("answer") else ""
            self.runs.insert("end", f"{when}  {r.get('user', ''):8} {r.get('bot', '')} · {r.get('task', '')}  –  "
                                    f"{r.get('result', '')}{extra}{answer}  ({guard})")
        self.root.after(3000, self.refresh_runs)


# ── stories: (arm now, what to do, optional next-step button) ───────────────────────────────────────
def _task_or_all(c: Controls) -> str:
    return c.target_task()


def story_outage(c: Controls):
    return (lambda: common.arm("*", "*", "api_503"),
            "The Pricing API is down for everyone.\n1. Start a task as two or three users (one Genie Bot window "
            "each).\n2. Each GenieGuard shows the same outage answer; the console shows ONE outage and one ticket.\n"
            "3. Click 'System back', then let the users rerun – their incidents resolve.",
            "System back", lambda: common.save_armed([r for r in common.armed() if not r["scenario"].startswith("api_")]))


def story_defect(c: Controls):
    task = _task_or_all(c)
    return (lambda: common.arm("*", task, "defect"),
            f"A bot defect in {'every task' if task == '*' else task}.\n1. User 1 runs it and clicks Raise ticket.\n"
            "2. User 2 runs it: 'Ticket already raised – Add me'.\n3. In Jira move the ticket to In Testing: the open "
            "windows change to 'A fix is ready'.\n4. Click 'Fix released', users click Run the task again.",
            "Fix released", lambda: common.arm("*", task, "clean"))


def story_user_fix(c: Controls):
    u, task = c.target_user(), _task_or_all(c)
    return (lambda: common.arm(u, task, "file_in_use"),
            "The user left the input file open.\n1. Start the task: GenieGuard says close the file and rerun.\n"
            "2. Click 'User closed the file', then Rerun in the GenieGuard window – resolved.",
            "User closed the file", lambda: common.arm(u, task, "clean"))


def story_busy_or_stuck(c: Controls):
    u = c.target_user()
    mine = next((x for x in c.users if x["user"] == u), None)
    tasks = [f"{t['bot']} · {t['task']}" for t in (mine or {}).get("tasks", [])]
    if u == "*" or len(tasks) < 2:
        return (lambda: None, "Pick ONE user with at least two tasks first.", "", None)

    def arm_now():
        common.arm(u, tasks[0], "long_run")
        common.arm(u, tasks[1], "frozen", "icon")
    return (arm_now, f"One user, two tasks at once.\n1. Start {tasks[0]} (large file) and {tasks[1]} (freezes).\n"
            "2. GenieGuard's strip shows both. The large one is reported as a long run and keeps going; only the "
            "frozen one is stopped after the hang limit.\n(Lower the limits in Incidents → Long runs → Limits for a "
            "shorter demo.)", "Everything clean", lambda: common.save_armed([]))


STORIES = {
    "System down for several users": story_outage,
    "Bot defect: raise, Add me, fix ready": story_defect,
    "User can fix it (file in use)": story_user_fix,
    "Two tasks at once: busy vs stuck": story_busy_or_stuck,
}


def main() -> None:
    Controls().root.mainloop()


if __name__ == "__main__":
    main()
