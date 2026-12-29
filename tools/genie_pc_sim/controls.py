"""Test controls – the presenter's panel (TestControls.bat).

Arm a scenario for a user and task: their NEXT runs run into it, until you change it. The bot and GenieGuard show only
what a real user would see – the scenario's name never appears on their screens. Stories arm several things at once
and tell you what to click next. The bottom list shows the runs on this PC as they happen.

Nothing goes over the network for a failure: an API failure happens inside the bot, exactly as the .NET call fails.

Users & tasks (second tab): add or remove test users (452xxxx), tick their tasks from the catalog (Genie Pulse's Bots &
tasks plus the BOT_LOG folders – Refresh from S3 reads folder names only), and set how each task asks for input:
straight away, a form with drop-downs, or an input-file list. The form data is completely dummy and stays on this PC.
"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

ALL_USERS, ALL_TASKS = "All users", "All tasks"
STEPS = {"Right after the form is filled": "form", "At the ICON login": "login", "At the Pricing API call": "pricing", "While creating ICON records": "icon"}


def load_users() -> list[dict]:
    """Test users and their tasks from Genie Pulse (the key the Genie Bot window saved), else the folders on this PC."""
    s = common.settings()
    try:
        key = common.load_key()
        if key:
            return common.hello(s["pulse_url"], key)["users"]
    except common.PulseError:
        pass
    users = []
    for d in sorted(common.ROOT.glob("452*")):
        tasks = [{"bot": b.name, "task": t.name} for b in (d / "Bots").glob("*") for t in b.glob("*") if t.is_dir()]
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
        tabs = ttk.Notebook(self.root)
        tabs.pack(fill="both", expand=True, padx=14)
        body = tk.Frame(tabs, padx=4, pady=6)
        tabs.add(body, text="  Scenarios  ")
        people = tk.Frame(tabs, padx=4, pady=6)
        tabs.add(people, text="  Users & tasks  ")
        self.editor = UsersAndTasks(people, self)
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
                self.step.current(3)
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


# ── Users & tasks ───────────────────────────────────────────────────────────────────────────────────
class UsersAndTasks:
    """Left: test users. Middle: the task catalog – tick the user's tasks. Right: how the selected task asks for input."""

    def __init__(self, parent: tk.Frame, controls: Controls):
        self.c = controls
        self.cat: list[dict] = []
        self.users: list[dict] = []
        self.shown: list[dict] = []
        self.ticked: set[str] = set()

        top = tk.Frame(parent)
        top.pack(fill="x", pady=(0, 6))
        self.note = tk.Label(top, text="", fg="#555", anchor="w")
        self.note.pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="Refresh from S3 (BOT_LOG folders)", command=self.refresh_s3).pack(side="right")
        ttk.Button(top, text="Reload", command=self.load).pack(side="right", padx=6)

        # users
        left = tk.LabelFrame(parent, text=" Test users ", padx=8, pady=6)
        left.pack(side="left", fill="y")
        self.ulist = tk.Listbox(left, height=16, width=30, exportselection=False)
        self.ulist.pack(fill="y", expand=True)
        self.ulist.bind("<<ListboxSelect>>", lambda _e: self.pick_user())
        add = tk.Frame(left)
        add.pack(fill="x", pady=(6, 0))
        tk.Label(add, text="Employee no.").grid(row=0, column=0, sticky="w")
        self.new_no = ttk.Entry(add, width=12)
        self.new_no.insert(0, "452")
        self.new_no.grid(row=0, column=1, sticky="w")
        tk.Label(add, text="Name").grid(row=1, column=0, sticky="w")
        self.new_name = ttk.Entry(add, width=18)
        self.new_name.grid(row=1, column=1, sticky="w")
        b = tk.Frame(left)
        b.pack(fill="x", pady=4)
        ttk.Button(b, text="Add user", command=self.add_user).pack(side="left")
        ttk.Button(b, text="Remove", command=self.remove_user).pack(side="left", padx=6)
        tk.Label(left, text="Test numbers only: 452xxxx.", fg="#777").pack(anchor="w")

        # catalog
        mid = tk.LabelFrame(parent, text=" Tasks – tick the user's tasks ", padx=8, pady=6)
        mid.pack(side="left", fill="both", expand=True, padx=10)
        sr = tk.Frame(mid)
        sr.pack(fill="x")
        tk.Label(sr, text="Search").pack(side="left")
        self.q = tk.StringVar()
        self.q.trace_add("write", lambda *_: self.fill_catalog())
        ttk.Entry(sr, textvariable=self.q, width=30).pack(side="left", padx=6)
        self.only_mine = tk.BooleanVar(value=False)
        ttk.Checkbutton(sr, text="Only this user's", variable=self.only_mine, command=self.fill_catalog).pack(side="left")
        self.tlist = tk.Listbox(mid, selectmode="multiple", exportselection=False, height=16)
        self.tlist.pack(fill="both", expand=True, pady=4)
        self.tlist.bind("<<ListboxSelect>>", lambda _e: self.tick_changed())
        bb = tk.Frame(mid)
        bb.pack(fill="x")
        ttk.Button(bb, text="Save this user's tasks", command=self.save_tasks).pack(side="left")
        self.count = tk.Label(bb, text="", fg="#555")
        self.count.pack(side="left", padx=8)
        ab = tk.Frame(mid)  # FR-32: the user sees the task (or bot) in the menu but has no access to it
        ab.pack(fill="x", pady=(4, 0))
        tk.Label(ab, text="Access (for the clicked task):").pack(side="left")
        self.no_task = tk.BooleanVar(value=False)
        self.no_bot = tk.BooleanVar(value=False)
        ttk.Checkbutton(ab, text="No access to this task", variable=self.no_task,
                        command=lambda: self.set_denied("task")).pack(side="left", padx=4)
        ttk.Checkbutton(ab, text="No access to the whole bot", variable=self.no_bot,
                        command=lambda: self.set_denied("bot")).pack(side="left", padx=4)

        # how the task asks for input
        right = tk.LabelFrame(parent, text=" How the task asks for input (dummy data) ", padx=8, pady=6)
        right.pack(side="left", fill="y")
        self.which = tk.Label(right, text="Click a task in the list.", fg="#555", wraplength=330, justify="left")
        self.which.pack(anchor="w")
        self.kind = tk.StringVar(value="batch")
        for k, label in common.TASK_TYPES.items():
            ttk.Radiobutton(right, text=label, value=k, variable=self.kind).pack(anchor="w")
        r = tk.Frame(right)
        r.pack(anchor="w", pady=4)
        tk.Label(r, text="Input rows").pack(side="left")
        self.rows = ttk.Spinbox(r, from_=1, to=100000, width=8)
        self.rows.pack(side="left", padx=6)
        tk.Label(right, text="Form fields – one per line:  Name | choice | A, B, C\n(or Name | date, Name | text | default)",
                 fg="#555", justify="left").pack(anchor="w", pady=(6, 0))
        self.fields = tk.Text(right, width=44, height=7, font=("Consolas", 9))
        self.fields.pack(anchor="w")
        tk.Label(right, text="Input files – one name per line", fg="#555").pack(anchor="w", pady=(6, 0))
        self.files = tk.Text(right, width=44, height=4, font=("Consolas", 9))
        self.files.pack(anchor="w")
        rb = tk.Frame(right)
        rb.pack(anchor="w", pady=6)
        ttk.Button(rb, text="Save", command=self.save_profile).pack(side="left")
        ttk.Button(rb, text="Back to the default", command=self.reset_profile).pack(side="left", padx=6)
        self.wait_line = tk.BooleanVar(value=common.log_waiting_line())
        ttk.Checkbutton(right, text="Bots write 'Waiting for user input' when a form\nis open (FR-28 – optional; "
                        "today's bots don't)", variable=self.wait_line, command=self.save_wait_line).pack(anchor="w", pady=(8, 0))
        self.current_task: dict | None = None
        self.load()

    # Genie Pulse calls (key saved by the Genie Bot window when a tester signed in)
    def _conn(self) -> tuple[str, str] | None:
        key = common.load_key()
        if not key:
            self.note.config(text="Sign in once in the Genie Bot window (GenieBot.bat) – it saves the simulator key.", fg="#b00020")
            return None
        return common.settings()["pulse_url"], key

    def _call(self, fn, *args):
        conn = self._conn()
        if conn is None:
            return None
        try:
            return fn(*conn, *args)
        except common.PulseError as e:
            self.note.config(text=str(e)[:160], fg="#b00020")
            return None

    def load(self) -> None:
        cat = self._call(common.catalog)
        hello = self._call(common.hello)
        if cat is None or hello is None:
            return
        self.cat = cat["tasks"]
        info = cat.get("bot_log") or {}
        self.users = [{"user": u["user"], "name": u.get("name", u["user"]), "denied": list(u.get("denied") or []),
                       "tasks": [f"{t['bot']}/{t['task']}" for t in u.get("tasks", [])]} for u in hello["users"]]
        self.note.config(fg="#555", text=f"{len(self.cat)} tasks: Genie Pulse's Bots & tasks + {info.get('tasks', 0)} from "
                         f"BOT_LOG{(' (refreshed ' + info['at'][:16].replace('T', ' ') + ' UTC)') if info.get('at') else ''}.")
        self.ulist.delete(0, "end")
        for u in self.users:
            self.ulist.insert("end", f"{u['user']} · {u['name']}  ({len(u['tasks'])} tasks)")
        if self.users:
            self.ulist.selection_set(0)
        self.pick_user()

    def refresh_s3(self) -> None:
        self.note.config(text="Listing BOT_LOG folders…", fg="#555")
        self.note.update()
        found = self._call(common.refresh_catalog)
        if found is not None:
            self.load()
            self.note.config(text=f"BOT_LOG: {found['bots']} bots, {found['tasks']} tasks found – folder names only, "
                             "no log was read.", fg="#107c10")

    def user(self) -> dict | None:
        sel = self.ulist.curselection()
        return self.users[sel[0]] if sel and sel[0] < len(self.users) else None

    def pick_user(self) -> None:
        u = self.user()
        self.ticked = set(u["tasks"]) if u else set()
        self.denied = set(u.get("denied") or []) if u else set()
        self.active_ref = ""
        self.fill_catalog()

    def fill_catalog(self) -> None:
        q = self.q.get().strip().lower()
        self.shown = [t for t in self.cat if (not q or q in t["ref"].lower())
                      and (not self.only_mine.get() or t["ref"] in self.ticked)]
        self.tlist.delete(0, "end")
        for n, t in enumerate(self.shown):
            kind = common.task_profile(t["bot"], t["task"])["type"]
            no = (" · NO ACCESS" if t["ref"] in self.denied else "") + (
                " · NO BOT ACCESS" if f"bot:{t['bot']}" in self.denied else "")
            self.tlist.insert("end", f"{t['bot']} · {t['task']}   [{kind}]   {t['source']}{no}")
            if t["ref"] in self.ticked:
                self.tlist.selection_set(n)
        self.count.config(text=f"{len(self.ticked)} ticked")

    def tick_changed(self) -> None:
        sel = set(self.tlist.curselection())
        for n, t in enumerate(self.shown):
            (self.ticked.add if n in sel else self.ticked.discard)(t["ref"])
        self.count.config(text=f"{len(self.ticked)} ticked – Save to keep")
        active = self.tlist.index("active")
        if 0 <= active < len(self.shown):
            t = self.shown[active]
            self.active_ref = t["ref"]
            self.no_task.set(t["ref"] in self.denied)
            self.no_bot.set(f"bot:{t['bot']}" in self.denied)
            self.show_profile(t)

    def set_denied(self, what: str) -> None:
        """Tick 'no access' for the clicked task or its bot; Save keeps it."""
        ref = getattr(self, "active_ref", "")
        if not ref:
            self.note.config(text="Click a task first.", fg="#9a6700")
            self.no_task.set(False)
            self.no_bot.set(False)
            return
        item = ref if what == "task" else f"bot:{ref.split('/', 1)[0]}"
        on = (self.no_task if what == "task" else self.no_bot).get()
        (self.denied.add if on else self.denied.discard)(item)
        if on:
            self.ticked.add(ref)  # the user must still see it in their menu
        self.fill_catalog()
        self.count.config(text=f"{len(self.ticked)} ticked · {len(self.denied)} without access – Save to keep")

    def save_tasks(self) -> None:
        u = self.user()
        if not u:
            return
        done = self._call(common.save_user, u["user"], u["name"], sorted(self.ticked), sorted(self.denied))
        if done is not None:
            self.note.config(text=f"Saved: {u['user']} has {len(done['tasks'])} tasks. The Genie Bot window shows them "
                             "after 'Refresh tasks'.", fg="#107c10")
            self.load()
            self.c.reload_users()

    def add_user(self) -> None:
        no, name = self.new_no.get().strip(), self.new_name.get().strip()
        if not common.USER_RE.match(no):
            messagebox.showwarning("Test users", "Test users are employee numbers 452xxxx (7 digits).")
            return
        if self._call(common.save_user, no, name or no, []) is not None:
            self.load()
            self.c.reload_users()

    def remove_user(self) -> None:
        u = self.user()
        if u and messagebox.askyesno("Test users", f"Remove test user {u['user']}? Their runs stay in Genie Pulse."):
            self._call(common.remove_user, u["user"])
            self.load()
            self.c.reload_users()

    # the selected task's input profile (on this PC only)
    def show_profile(self, t: dict) -> None:
        self.current_task = t
        p = common.task_profile(t["bot"], t["task"])
        self.which.config(text=f"{t['bot']} · {t['task']}", fg="#111")
        self.kind.set(p["type"])
        self.rows.delete(0, "end")
        self.rows.insert(0, str(p["rows"]))
        self.fields.delete("1.0", "end")
        for f in p["fields"]:
            extra = ", ".join(f["choices"]) if f["kind"] == "choice" else f.get("default", "")
            self.fields.insert("end", f"{f['name']} | {f['kind']}{(' | ' + extra) if extra else ''}\n")
        self.files.delete("1.0", "end")
        self.files.insert("end", "\n".join(p["files"]))

    def save_profile(self) -> None:
        t = self.current_task
        if not t:
            return
        fields = []
        for line in self.fields.get("1.0", "end").splitlines():
            parts = [x.strip() for x in line.split("|")]
            if not parts[0]:
                continue
            kind = parts[1] if len(parts) > 1 and parts[1] in ("choice", "date", "text") else "text"
            extra = parts[2] if len(parts) > 2 else ""
            fields.append({"name": parts[0], "kind": kind, "default": "" if kind == "choice" else extra,
                           "choices": [x.strip() for x in extra.split(",") if x.strip()] if kind == "choice" else []})
        files = [x.strip() for x in self.files.get("1.0", "end").splitlines() if x.strip()]
        kind = self.kind.get()
        if kind == "form" and not fields:
            messagebox.showwarning("Form", "A form task needs at least one field.")
            return
        if kind == "file" and not files:
            messagebox.showwarning("Input files", "A file task needs at least one file name.")
            return
        common.save_profile(t["bot"], t["task"], {"type": kind, "rows": self.rows.get(), "fields": fields, "files": files})
        self.note.config(text=f"Saved how {t['task']} asks for input – used from its next run.", fg="#107c10")
        self.fill_catalog()

    def reset_profile(self) -> None:
        if self.current_task:
            common.save_profile(self.current_task["bot"], self.current_task["task"], None)
            self.show_profile(self.current_task)
            self.fill_catalog()

    def save_wait_line(self) -> None:
        s = common.settings()
        s["log_waiting_line"] = bool(self.wait_line.get())
        common.save_settings(s)


# ── stories: (arm now, what to do, optional next-step button) ───────────────────────────────────────
def _task_or_all(c: Controls) -> str:
    return c.target_task()


def story_outage(c: Controls):
    return (lambda: common.arm("*", "*", "api_503"),
            "The Pricing API is down for everyone.\n1. As two or three users (one Genie Bot window each): open the "
            "bot and run a task.\n2. Each GenieGuard shows the same outage answer; the console shows ONE outage and one ticket.\n"
            "3. Click 'System back', then let the users rerun – their incidents resolve.",
            "System back", lambda: common.save_armed([r for r in common.armed() if not r["scenario"].startswith("api_")]))


def story_defect(c: Controls):
    task = _task_or_all(c)
    return (lambda: common.arm("*", task, "defect"),
            f"A bot defect in {'every task' if task == '*' else task}.\n1. User 1 runs it and clicks Raise ticket.\n"
            "2. User 2 runs it: 'Ticket already raised – Add me'.\n3. In Jira move the ticket to In Testing: the open "
            "windows change to 'A fix is ready'.\n4. Click 'Fix released'; users click Run the task again – the Genie "
            "Bot window opens: open the bot and pick the task again.",
            "Fix released", lambda: common.arm("*", task, "clean"))


def story_user_fix(c: Controls):
    u, task = c.target_user(), _task_or_all(c)
    return (lambda: common.arm(u, task, "file_in_use"),
            "The user left the input file open.\n1. Open the bot and run the task: GenieGuard says close the file and "
            "rerun.\n2. Click 'User closed the file', then Rerun in GenieGuard: the Genie Bot window opens – open the "
            "bot, pick the task again – resolved.",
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
    return (arm_now, f"One user, two tasks at once.\n1. Open the bot twice: run {tasks[0]} (large file) in one window and "
            f"{tasks[1]} (freezes) in the other.\n2. GenieGuard's strip shows both windows. The large one is reported as a long run and keeps going; only the "
            "frozen one is stopped after the hang limit.\n(Lower the limits in Incidents → Long runs → Limits for a "
            "shorter demo.)", "Everything clean", lambda: common.save_armed([]))


def story_form(c: Controls):
    u, task = c.target_user(), _task_or_all(c)
    return (lambda: common.arm(u, task, "wrong_selection"),
            "A task with a form (set it in Users & tasks).\n1. Open the bot and run it: the bot asks for fund, date… – leave the form "
            "open for a minute: GenieGuard shows 'waiting for the user's input', the Run monitor shows Waiting – never "
            "stopped.\n2. Press Run: nothing is found for the selection → answer: check the selection.\n3. Click "
            "'Selection fixed', rerun – resolved. (Cancel on the form = Cancelled, no incident.)",
            "Selection fixed", lambda: common.arm(u, task, "clean"))


STORIES = {
    "Form task: waiting, wrong selection, cancel": story_form,
    "System down for several users": story_outage,
    "Bot defect: raise, Add me, fix ready": story_defect,
    "User can fix it (file in use)": story_user_fix,
    "Two bot windows: busy vs stuck": story_busy_or_stuck,
}


def main() -> None:
    Controls().root.mainloop()


if __name__ == "__main__":
    main()
