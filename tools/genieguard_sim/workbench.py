"""GenieGuard workbench – a Windows app to play any test user's PC against Genie Pulse.

Pick a test user (employee number 452xxxx), one of their tasks (Bots & tasks + the BOT_LOG folders) and what should
happen; the run goes
the real way: log + meta.json to the S3 mailbox, Genie Pulse's answer back, the user's choice back again. Open several
users' PCs side by side. DEV or UAT only; every run is marked simulated.

    cd backend
    .venv\\Scripts\\python ..\\tools\\genieguard_sim\\workbench.py

Standard library window (tkinter); the logic is in backend/src/genie_ai/sim/workbench.py.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent.parent / "backend"

BLUE, INK, MUTED, AMBER_BG, RED_BG, GREEN_BG, PANEL = "#1f3a93", "#1b1f2a", "#5b6273", "#fff4d6", "#fde8e8", "#e6f4ea", "#f3f5fa"
AMBER = "#8a5a00"
FONT = "{Segoe UI} 10"


def _bootstrap():
    """The service's settings come from backend/.env – the same as the command-line simulator."""
    sys.path[:0] = [str(HERE), str(BACKEND / "src")]
    if not Path(".env").exists() and (BACKEND / ".env").exists():
        os.chdir(BACKEND)
    from genie_ai.sim import workbench as engine

    return engine


def _fit(win) -> None:
    """Size a window to what it holds (Windows display scaling makes text bigger than fixed pixel sizes)."""
    win.update_idletasks()
    win.minsize(win.winfo_reqwidth(), win.winfo_reqheight())


def _dpi_aware() -> None:
    """Sharp text on Windows with display scaling (125 %, 150 %); Tk then scales its fonts itself."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001 – older Windows: blurry but works
            pass


def _rerun_allowed(snap: dict) -> bool:
    if snap["phase"] == "fix_ready":
        return True
    r = (snap.get("doc") or {}).get("rerun") or {}
    return bool(r.get("allowed")) or r.get("mode") in ("offer", "auto", "after_user_fix")


# ── the main window: test users ───────────────────────────────────────────────────────────────
class App:
    def __init__(self, engine, root=None):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk, self.e = tk, ttk, engine
        self.bench = engine.Workbench()
        self.windows: dict[str, PcWindow] = {}
        self.root = root or tk.Tk()
        r = self.root
        r.title("GenieGuard workbench")
        r.configure(bg="white")
        r.option_add("*Font", FONT)
        try:  # table rows don't follow display scaling by themselves
            from tkinter import font as tkfont

            ttk.Style(r).configure("Treeview", rowheight=int(tkfont.nametofont("TkDefaultFont").metrics("linespace") * 1.5))
        except Exception:  # noqa: BLE001
            pass

        try:
            info = self.bench.info()
        except engine.WorkbenchError as ex:
            info = {"env": "?", "polls_here": False, "error": str(ex)}
        top = tk.Frame(r, bg=BLUE)
        top.pack(fill="x")
        tk.Label(top, text="GenieGuard workbench", fg="white", bg=BLUE, font="{Segoe UI} 12 bold", padx=14,
                 pady=8).pack(side="left")
        tk.Label(top, text=f"SIMULATOR · {info['env']}", fg=BLUE, bg="#ffd54d", font="{Segoe UI} 8 bold",
                 padx=6).pack(side="right", padx=10)

        body = tk.Frame(r, bg="white", padx=14, pady=10)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Test users", bg="white", fg=INK, font="{Segoe UI} 11 bold", anchor="w").pack(fill="x")
        tk.Label(body, text="Employee numbers 452xxxx only. Each user runs the tasks you give them; open their PC to "
                            "run one.", bg="white", fg=MUTED, anchor="w", justify="left", wraplength=580).pack(fill="x")
        cols = ("user", "name", "tasks")
        self.tree = ttk.Treeview(body, columns=cols, show="headings", height=8, selectmode="browse")
        for c, label, w in (("user", "Employee no.", 110), ("name", "Name", 150), ("tasks", "Tasks", 320)):
            self.tree.heading(c, text=label)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, pady=(8, 6))
        self.tree.bind("<Double-1>", lambda _e: self.open_pc())

        row = tk.Frame(body, bg="white")
        row.pack(fill="x")
        ttk.Button(row, text="Open PC", command=self.open_pc).pack(side="left")
        ttk.Button(row, text="Add user…", command=lambda: self.edit_user(None)).pack(side="left", padx=6)
        ttk.Button(row, text="Edit…", command=lambda: self.edit_user(self.selected())).pack(side="left")
        ttk.Button(row, text="Remove", command=self.remove).pack(side="left", padx=6)
        ttk.Button(row, text="Refresh tasks from S3", command=self.refresh_tasks).pack(side="right")
        ttk.Button(row, text="Scenario packs…", command=self.open_packs).pack(side="right", padx=6)
        self.packs_win = None
        self.tasks_info = tk.Label(body, text="", bg="white", fg=MUTED, anchor="w", justify="left", wraplength=580)
        self.tasks_info.pack(fill="x", pady=(4, 0))

        tk.Label(body, text="Timeline – every PC", bg="white", fg=INK, font="{Segoe UI} 11 bold",
                 anchor="w").pack(fill="x", pady=(10, 0))
        self.timeline = tk.Listbox(body, height=8, relief="flat", bg=PANEL)
        self.timeline.pack(fill="both", expand=True, pady=(4, 0))
        self._tl_n = -1

        foot = tk.Frame(r, bg=PANEL, padx=12, pady=8)
        foot.pack(fill="x", side="bottom")
        how = info.get("error") or ("Genie Pulse's poller is off – this app hands each file over itself"
                                    if info.get("polls_here") else "Genie Pulse's poller reads the mailbox")
        ttk.Button(foot, text="Clear simulated test data", command=self.cleanup).pack(side="right")
        try:
            db = engine.database_label()
        except Exception:  # noqa: BLE001
            db = "unknown"
        tk.Label(foot, text=f"{how}\nDatabase: {db}", bg=PANEL, fg=MUTED, anchor="w", justify="left",
                 wraplength=460).pack(side="left", fill="x", expand=True)
        self.refresh()
        self.show_tasks_info()
        _fit(r)
        self.tick()

    def tick(self) -> None:
        try:
            events = self.e.timeline()
        except Exception:  # noqa: BLE001
            events = []
        if len(events) != self._tl_n:
            self._tl_n = len(events)
            self.timeline.delete(0, "end")
            for ev in reversed(events):
                self.timeline.insert("end", f"{ev['at']}  {ev['name']} ({ev['user']}) – {ev['text']}")
        self.root.after(1000, self.tick)

    def open_packs(self) -> None:
        if self.packs_win is not None and self.packs_win.alive():
            self.packs_win.win.lift()
            return
        self.packs_win = PacksWindow(self)

    def show_tasks_info(self) -> None:
        try:
            i = self.e.log_catalog_info()
            n = len(self.e.catalog())
        except Exception as ex:  # noqa: BLE001
            self.tasks_info.configure(text=f"Tasks: {type(ex).__name__}")
            return
        when = i["at"][:16].replace("T", " ") if i["at"] else "never – click Refresh tasks from S3"
        self.tasks_info.configure(text=f"{n} bot tasks to choose from (Bots & tasks + {i['tasks']} folders in "
                                       f"{i['root']}, last read {when})")

    def refresh_tasks(self) -> None:
        from tkinter import messagebox

        try:
            got = self.e.refresh_from_logs()
        except self.e.WorkbenchError as ex:
            return self.error(ex)
        self.show_tasks_info()
        messagebox.showinfo("Refresh tasks from S3", f"Found {got['tasks']} task folders of {got['bots']} bots in "
                                                     f"{got['root']}.", parent=self.root)
        return None

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for u in self.e.load_users():
            tasks = ", ".join(t.replace("/", " · ") for t in u.get("tasks", [])) or "– no tasks yet –"
            self.tree.insert("", "end", iid=u["user"], values=(u["user"], u["name"], tasks))

    def selected(self) -> dict | None:
        sel = self.tree.selection()
        return next((u for u in self.e.load_users() if sel and u["user"] == sel[0]), None)

    def error(self, ex: Exception, parent=None) -> None:
        from tkinter import messagebox

        messagebox.showerror("GenieGuard workbench", str(ex), parent=parent or self.root)

    def open_pc(self) -> None:
        u = self.selected()
        if u is None:
            return self.error(Exception("Select a user first."))
        if not u.get("tasks"):
            return self.error(Exception("Give this user at least one task (Edit…)."))
        w = self.windows.get(u["user"])
        if w is not None and w.alive():
            w.win.deiconify()
            w.win.lift()
            return None
        try:
            pc = self.bench.pc(u["user"])
        except self.e.WorkbenchError as ex:
            return self.error(ex)
        self.windows[u["user"]] = PcWindow(self, pc, u)
        return None

    def edit_user(self, u: dict | None) -> None:
        UserDialog(self, u)

    def remove(self) -> None:
        from tkinter import messagebox

        u = self.selected()
        if u and messagebox.askyesno("Remove user", f"Remove {u['name']} ({u['user']}) from the workbench?\n"
                                     "Their runs stay in Genie Pulse.", parent=self.root):
            self.e.remove_user(u["user"])
            self.refresh()

    def cleanup(self) -> None:
        from tkinter import messagebox

        if not messagebox.askyesno("Clear simulated test data",
                                   "Start again?\n\nSimulated incidents still open in Genie Pulse are closed, known "
                                   "issues and outages made only of simulated runs are closed, and the files the "
                                   "simulator wrote to S3 are deleted.\n\nReal incidents are never touched and nothing "
                                   "is deleted from the database.", parent=self.root):
            return
        try:
            out = self.bench.cleanup()
        except self.e.WorkbenchError as ex:
            return self.error(ex)
        messagebox.showinfo("Clear simulated test data",
                            f"Closed {out.get('closed', 0)} incident(s), {out.get('dismissed', 0)} known issue(s) and "
                            f"{out.get('recovered', 0)} outage(s). Deleted {out.get('files', {}).get('deleted', 0)} "
                            "file(s).", parent=self.root)
        return None


class PacksWindow:
    """Scenario packs: short stories that play themselves on several test PCs, pausing where a person must act."""

    def __init__(self, app: App):
        import tkinter as tk
        from tkinter import ttk

        from genie_ai.sim import packs

        self.app, self.packs, self.tk = app, packs, tk
        self.player = packs.Player(app.bench)
        w = self.win = tk.Toplevel(app.root)
        w.title("Scenario packs")
        w.configure(bg="white")
        body = tk.Frame(w, bg="white", padx=14, pady=10)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="Scenario packs", bg="white", fg=INK, font="{Segoe UI} 11 bold", anchor="w").pack(fill="x")
        tk.Label(body, text="Each pack plays a short story on the pack's own test users (4529001–4529006) and real "
                            "tasks from your list. Where a person must act (Jira, a rule, a look in the console) the "
                            "pack waits for Continue.", bg="white", fg=MUTED, anchor="w", justify="left",
                 wraplength=620).pack(fill="x")
        self.list = tk.Listbox(body, height=len(packs.PACKS), relief="flat", bg=PANEL, exportselection=False)
        for p in packs.PACKS:
            self.list.insert("end", p.title)
        self.list.pack(fill="x", pady=(8, 4))
        self.list.bind("<<ListboxSelect>>", lambda _e: self.show_story())
        self.story = tk.Label(body, text="", bg="white", fg=INK, anchor="w", justify="left", wraplength=620)
        self.story.pack(fill="x")
        row = tk.Frame(body, bg="white")
        row.pack(fill="x", pady=6)
        ttk.Button(row, text="Play", command=self.play).pack(side="left")
        ttk.Button(row, text="Play all", command=lambda: self.play(all_packs=True)).pack(side="left", padx=6)
        self.cont = ttk.Button(row, text="Continue", command=self.player.resume, state="disabled")
        self.cont.pack(side="left")
        self.look = ttk.Button(row, text="Open in console", command=self.open_console, state="disabled")
        self.look.pack(side="left", padx=6)
        ttk.Button(row, text="Stop", command=self.player.stop).pack(side="right")
        self.status = tk.Label(body, text="Pick a pack.", bg="#fff8e1", fg=INK, anchor="w", justify="left",
                               wraplength=620, padx=8, pady=6)
        self.status.pack(fill="x", pady=(2, 6))
        self.log = tk.Listbox(body, height=14, relief="flat", bg=PANEL)
        self.log.pack(fill="both", expand=True)
        self._n = -1
        _fit(w)
        self.tick()

    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except self.tk.TclError:
            return False

    def show_story(self) -> None:
        sel = self.list.curselection()
        if sel:
            self.story.configure(text=self.packs.PACKS[sel[0]].story)

    def play(self, all_packs: bool = False) -> None:
        sel = self.list.curselection()
        keys = [p.key for p in self.packs.PACKS] if all_packs else (
            [self.packs.PACKS[sel[0]].key] if sel else [])
        if not keys:
            return self.app.error(RuntimeError("pick a pack first"), self.win)
        try:
            self.player.play(keys)
        except Exception as ex:  # noqa: BLE001 – shown to the presenter
            return self.app.error(ex, self.win)
        self.app.refresh()
        return None

    def open_console(self) -> None:
        import webbrowser

        from genie_ai.config import get_settings

        base = get_settings().console_base_url.rstrip("/")
        st = self.player.state()
        if base and st["look"]:
            webbrowser.open(base + st["look"])

    def tick(self) -> None:
        if not self.alive():
            return
        st = self.player.state()
        if st["waiting"]:
            text = "Your turn: " + st["waiting"]
        elif st["running"]:
            text = f"Playing: {st['title']} – step {st['step']} of {st['steps']}"
        else:
            text = "Finished." + (f" {st['failed']} step(s) did not go as expected – see the log." if st["failed"] else
                                  "") if st["log"] else "Pick a pack."
        self.status.configure(text=text, bg="#fff8e1" if st["waiting"] else PANEL)
        self.cont.configure(state="normal" if st["waiting"] else "disabled")
        self.look.configure(state="normal" if st["look"] else "disabled")
        if len(st["log"]) != self._n:
            self._n = len(st["log"])
            self.log.delete(0, "end")
            mark = {"ok": "✓", "fail": "✕", "wait": "…", "error": "✕"}
            for e in st["log"]:
                self.log.insert("end", f"{e['at']}  {mark.get(e['result'], ' ')} {e['text']}")
            self.log.see("end")
        self.win.after(700, self.tick)


class UserDialog:
    def __init__(self, app: App, u: dict | None):
        tk, ttk = app.tk, app.ttk
        self.app, self.u = app, u
        d = self.win = tk.Toplevel(app.root)
        d.title("Edit test user" if u else "Add test user")
        d.configure(bg="white", padx=14, pady=12)
        d.transient(app.root)
        row = tk.Frame(d, bg="white")  # packed first, at the bottom: always visible, whatever the scaling
        row.pack(fill="x", side="bottom", pady=(8, 0))
        ttk.Button(row, text="Save", command=self.save).pack(side="right")
        ttk.Button(row, text="Cancel", command=d.destroy).pack(side="right", padx=6)
        tk.Label(d, text="Employee number (452xxxx)", bg="white", anchor="w").pack(fill="x")
        self.user = ttk.Entry(d)
        self.user.pack(fill="x", pady=(2, 8))
        tk.Label(d, text="Name shown on the PC window", bg="white", anchor="w").pack(fill="x")
        self.name = ttk.Entry(d)
        self.name.pack(fill="x", pady=(2, 8))
        tk.Label(d, text="Tasks this user runs – click to select, Ctrl+click for several", bg="white",
                 anchor="w").pack(fill="x")
        try:
            cat = app.e.catalog()
            self.refs, problem = [t["ref"] for t in cat], ""
            self.sources = {t["ref"]: t.get("source", "") for t in cat}
        except Exception as ex:  # noqa: BLE001 – say it in the dialog instead of an empty list
            self.refs, problem = [], f"Could not read Bots & tasks: {type(ex).__name__}: {ex}"
            self.sources = {}
        if not self.refs:
            if not problem:
                try:
                    c = app.e.catalog_counts()
                except Exception:  # noqa: BLE001
                    c = {"all": 0, "disabled": 0}
                problem = (f"All {c['all']} bot tasks are switched off in Bots & tasks." if c["all"] and c["all"] == c["disabled"]
                           else "No bot tasks yet. Close this and click Refresh tasks from S3 to list the task "
                                "folders in BOT_LOG, or let Genie Pulse process a log (Log intake → Fetch logs). "
                                "Check that the database below is the one Genie Pulse uses.")
            tk.Label(d, text=f"{problem}\nDatabase: {app.e.database_label()}", bg=RED_BG, fg=INK, anchor="w",
                     justify="left", wraplength=420, padx=8, pady=6).pack(fill="x", pady=(2, 4))
        box = tk.Frame(d, bg="white")
        box.pack(fill="both", expand=True, pady=(2, 0))
        self.tasks = tk.Listbox(box, selectmode="extended", height=10, width=48, exportselection=False)
        sb = ttk.Scrollbar(box, command=self.tasks.yview)
        self.tasks.configure(yscrollcommand=sb.set)
        self.tasks.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for ref in self.refs:
            src = self.sources.get(ref, "")
            self.tasks.insert("end", ref.replace("/", " · ") + ("   (BOT_LOG folder only)" if src == "BOT_LOG" else ""))
        if u:
            self.user.insert(0, u["user"])
            self.user.configure(state="disabled")
            self.name.insert(0, u["name"])
            for i, ref in enumerate(self.refs):
                if ref in u.get("tasks", []):
                    self.tasks.selection_set(i)
        _fit(d)

    def save(self) -> None:
        user = self.u["user"] if self.u else self.user.get()
        tasks = [self.refs[i] for i in self.tasks.curselection() if i < len(self.refs)]
        try:
            self.app.e.save_user(user, self.name.get(), tasks)
        except self.app.e.WorkbenchError as ex:
            return self.app.error(ex, self.win)
        self.app.refresh()
        self.win.destroy()
        return None


# ── one user's PC ─────────────────────────────────────────────────────────────────────────────
class PcWindow:
    FIX_CHECK_S = 30  # FR-20: GenieGuard re-reads the answers of open failed runs every 30 minutes; faster here
    TICKET_CHECK_S = 5  # after Raise ticket / Add me: until the ticket number appears

    def __init__(self, app: App, pc, u: dict):
        tk, ttk = app.tk, app.ttk
        self.app, self.pc, self.e = app, pc, app.e
        self.refs = u["tasks"]
        w = self.win = tk.Toplevel(app.root)
        w.title(f"GenieGuard – {pc.name} ({pc.user})")
        w.configure(bg="white")
        w.protocol("WM_DELETE_WINDOW", self.hide)

        top = tk.Frame(w, bg=BLUE)
        top.pack(fill="x")
        tk.Label(top, text="GenieGuard", fg="white", bg=BLUE, font="{Segoe UI} 12 bold", padx=14, pady=8).pack(side="left")
        tk.Label(top, text=f"{pc.name} · {pc.user}", fg="#dfe6ff", bg=BLUE).pack(side="left")
        tk.Label(top, text="SIMULATOR", fg=BLUE, bg="#ffd54d", font="{Segoe UI} 8 bold", padx=6).pack(side="right", padx=10)
        self.power = ttk.Button(top, text="Close bot & GenieGuard", command=self.toggle_guard)
        self.power.pack(side="right", padx=4, pady=6)

        # the wrapper's task menu + what should happen
        form = tk.Frame(w, bg=PANEL, padx=12, pady=10)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        tk.Label(form, text="Select a task", bg=PANEL).grid(row=0, column=0, sticky="w")
        self.task = ttk.Combobox(form, state="readonly", values=[r.replace("/", " · ") for r in self.refs])
        self._task_marks = ""
        self.task.grid(row=0, column=1, sticky="ew", padx=8)
        self.task.current(0)
        self.task.bind("<<ComboboxSelected>>", lambda _e: self.outcome_changed())
        tk.Label(form, text="What happens", bg=PANEL).grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.outcome = ttk.Combobox(form, state="readonly", values=[o.label for o in self.e.OUTCOMES])
        self.outcome.grid(row=1, column=1, sticky="ew", padx=8, pady=(6, 0))
        self.outcome.current(1)
        self.outcome.bind("<<ComboboxSelected>>", lambda _e: self.outcome_changed())
        self.run_btn = ttk.Button(form, text="Run", command=self.run)
        self.run_btn.grid(row=0, column=2, rowspan=2, sticky="ns")
        self.note = tk.Label(form, text="", bg=PANEL, fg=MUTED, anchor="w", justify="left", wraplength=640)
        self.note.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self.extra = tk.Frame(form, bg=PANEL)
        self.extra.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self.unattended = tk.BooleanVar(value=False)
        ttk.Checkbutton(form, text="Overnight run (unattended – no window)", variable=self.unattended).grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.system = self.seconds = self.exc = self.msg = None
        self.systems: list[dict] = []

        # the bot's log, the answer, the history
        tk.Label(w, text="Bot log (task folder)", bg="white", fg=MUTED, anchor="w", padx=12).pack(fill="x", pady=(8, 0))
        self.log = tk.Text(w, height=9, width=96, font="{Consolas} 9", bg="#0f1424", fg="#d8deea", relief="flat", padx=8,
                           pady=6, wrap="word")
        self.log.pack(fill="x", padx=12)
        self.log.configure(state="disabled")
        self.answer = tk.Frame(w, bg="white", padx=12, pady=8, highlightthickness=1, highlightbackground="#dfe3ec")
        self.answer.pack(fill="x", padx=12, pady=8)

        tabs = ttk.Notebook(w)
        tabs.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        mine = tk.Frame(tabs, bg="white")
        self.issues = ttk.Treeview(mine, columns=("task", "status"), show="headings", height=4)
        for c, label, wd in (("task", "Task", 200), ("status", "Status", 480)):
            self.issues.heading(c, text=label)
            self.issues.column(c, width=wd, anchor="w")
        self.issues.pack(fill="both", expand=True)
        irow = tk.Frame(mine, bg="white")
        irow.pack(fill="x", pady=(4, 0))
        ttk.Button(irow, text="Check for update", command=self.check_updates).pack(side="left")
        ttk.Button(irow, text="Show", command=self.show_issue).pack(side="left", padx=6)
        ttk.Button(irow, text="Rerun – it works", command=lambda: self.rerun_issue(True)).pack(side="left")
        ttk.Button(irow, text="Rerun – fails again", command=lambda: self.rerun_issue(False)).pack(side="left", padx=6)
        tabs.add(mine, text="My open issues")
        self._issues_key = None
        hist = tk.Frame(tabs, bg="white")
        self.notes = tk.Listbox(hist, height=6, relief="flat")
        self.notes.pack(fill="both", expand=True)
        tabs.add(hist, text="What happened")
        runs = tk.Frame(tabs, bg="white")
        cols = ("incident", "at", "task", "state", "title")
        self.runs = ttk.Treeview(runs, columns=cols, show="headings", height=5)
        for c, label, wd in (("incident", "Incident", 70), ("at", "When", 130), ("task", "Task", 170),
                             ("state", "State", 120), ("title", "Answer", 220)):
            self.runs.heading(c, text=label)
            self.runs.column(c, width=wd, anchor="w")
        self.runs.pack(fill="both", expand=True)
        rrow = tk.Frame(runs, bg="white")
        rrow.pack(fill="x")
        ttk.Button(rrow, text="Refresh", command=self.load_runs).pack(side="left")
        ttk.Button(rrow, text="Check for fixes now", command=self.check_fixes).pack(side="left", padx=6)
        tabs.add(runs, text="My runs in Genie Pulse")
        mail = tk.Frame(tabs, bg="white")
        self.mail = ttk.Treeview(mail, columns=("at", "status", "subject"), show="headings", height=5)
        for c, label, wd in (("at", "When", 130), ("status", "Status", 90), ("subject", "Subject", 480)):
            self.mail.heading(c, text=label)
            self.mail.column(c, width=wd, anchor="w")
        self.mail.pack(fill="both", expand=True)
        self.mail.bind("<<TreeviewSelect>>", lambda _e: self.show_mail())
        self.mail_body = tk.Text(mail, height=6, wrap="word", relief="flat", bg=PANEL, padx=8, pady=6)
        self.mail_body.pack(fill="both", expand=True, pady=(4, 0))
        self.mail_body.configure(state="disabled")
        ttk.Button(mail, text="Refresh", command=self.load_mail).pack(anchor="w", pady=(4, 0))
        tabs.add(mail, text="Mailbox")
        self._mails: dict[str, dict] = {}
        chk = tk.Frame(tabs, bg="white")
        self.chk = ttk.Treeview(chk, columns=("result", "title"), show="headings", height=5)
        for c, label, wd in (("result", "Result", 90), ("title", "Scenario", 560)):
            self.chk.heading(c, text=label)
            self.chk.column(c, width=wd, anchor="w")
        self.chk.pack(fill="both", expand=True)
        self.chk.bind("<<TreeviewSelect>>", lambda _e: self.show_check())
        self.chk_body = tk.Label(chk, text="Select a scenario to see how to test it and what should happen.", bg=PANEL,
                                 fg=INK, anchor="w", justify="left", wraplength=680, padx=8, pady=6)
        self.chk_body.pack(fill="x", pady=(4, 0))
        crow = tk.Frame(chk, bg="white")
        crow.pack(fill="x", pady=(4, 0))
        ttk.Button(crow, text="Pass", command=lambda: self.mark_check("pass")).pack(side="left")
        ttk.Button(crow, text="Fail", command=lambda: self.mark_check("fail")).pack(side="left", padx=6)
        ttk.Button(crow, text="Clear", command=lambda: self.mark_check("")).pack(side="left")
        tabs.add(chk, text="Test checklist")
        self.load_checks()

        self._shown_lines, self._shown_key, self._notes_n, self._ticks = 0, None, 0, 0
        self.outcome_changed()
        self.load_runs()
        self.load_mail()
        _fit(w)
        self.tick()

    # -- window helpers
    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except Exception:  # noqa: BLE001
            return False

    def hide(self) -> None:
        self.win.withdraw()  # the PC keeps running in the background (its fix checks too)

    def ref(self) -> str:
        return self.refs[self.task.current()]

    # -- my open issues (one per task) and the checklist
    def _selected_issue(self) -> str:
        sel = self.issues.selection()
        if sel:
            return sel[0]
        snap = self.pc.snapshot()
        return snap["focus"] if snap["open_issues"] else ""

    def check_updates(self) -> None:
        threading.Thread(target=lambda: self._quiet(self.pc.check_updates), daemon=True).start()

    def show_issue(self) -> None:
        ref = self._selected_issue()
        if ref:
            self._do(self.pc.focus_on, ref)

    def rerun_issue(self, works: bool) -> None:
        ref = self._selected_issue()
        if not ref:
            return self.app.error(Exception("No open issue selected."), self.win)
        self._do(self.pc.run, ref, "clean" if works else "same-open", check_open=False)
        return None

    def load_checks(self) -> None:
        self.chk.delete(*self.chk.get_children())
        self._checks = {c["id"]: c for c in self.e.checklist()}
        for c in self._checks.values():
            mark = {"pass": "✔ Pass", "fail": "✘ Fail"}.get(c["result"], "–")
            self.chk.insert("", "end", iid=c["id"], values=(mark + (f" {c['at']}" if c["at"] else ""), c["title"]))

    def show_check(self) -> None:
        sel = self.chk.selection()
        c = self._checks.get(sel[0]) if sel else None
        if c:
            self.chk_body.configure(text=f"How: {c['how']}\nExpected: {c['expected']}")

    def mark_check(self, result: str) -> None:
        sel = self.chk.selection()
        if not sel:
            return
        self._do(self.e.set_checklist, sel[0], result)
        self.load_checks()
        self.chk.selection_set(sel[0])

    def _refresh_issues(self, snap: dict) -> None:
        items = snap.get("open_issues") or []
        key = repr([(i["ref"], i["status"], i["focus"]) for i in items])
        if key == self._issues_key:
            return
        self._issues_key = key
        self.issues.delete(*self.issues.get_children())
        for i in items:
            self.issues.insert("", "end", iid=i["ref"], values=(i["task"] + (" ◀" if i["focus"] else ""), i["status"]))
        marks = {i["ref"]: i for i in items}
        values = [r.replace("/", " · ") + (f"   · open {marks[r]['key']}" if marks.get(r, {}).get("key") else
                                           "   · open failure" if r in marks else "") for r in self.refs]
        cur = self.task.current()
        self.task.configure(values=values)
        if 0 <= cur < len(values):
            self.task.current(cur)

    def outcome_key(self) -> str:
        return self.e.OUTCOMES[self.outcome.current()].key

    def outcome_changed(self) -> None:
        tk, ttk = self.app.tk, self.app.ttk
        o = self.e.OUTCOMES[self.outcome.current()]
        self.note.configure(text=o.note)
        for c in self.extra.winfo_children():
            c.destroy()
        self.system = self.seconds = self.exc = self.msg = None
        if o.needs == "system":
            bot, task = self.e.split_ref(self.ref())
            self.systems = self.e.systems_for(bot, task)
            tk.Label(self.extra, text="System that is down", bg=PANEL).pack(side="left")
            self.system = ttk.Combobox(self.extra, state="readonly", width=32,
                                       values=[s["name"] + (" (needs 2+ users at once)" if s["needs_more_users"] else "")
                                               for s in self.systems])
            self.system.pack(side="left", padx=8)
            if self.systems:
                self.system.current(0)
            else:
                tk.Label(self.extra, text="No system is set up for this task (Runbooks → Systems).", bg=PANEL,
                         fg=MUTED).pack(side="left")
        elif o.needs == "busy":
            tk.Label(self.extra, text="Busy without logging for (seconds)", bg=PANEL).pack(side="left")
            self.seconds = ttk.Spinbox(self.extra, from_=5, to=300, width=6)
            self.seconds.set(20)
            self.seconds.pack(side="left", padx=8)
        elif o.needs == "seconds":
            tk.Label(self.extra, text="Stop the bot after (seconds of silence)", bg=PANEL).pack(side="left")
            self.seconds = ttk.Spinbox(self.extra, from_=5, to=300, width=6)
            self.seconds.set(30)
            self.seconds.pack(side="left", padx=8)
        elif o.needs == "error":
            tk.Label(self.extra, text="Exception", bg=PANEL).pack(side="left")
            self.exc = ttk.Entry(self.extra, width=28)
            self.exc.insert(0, "System.TimeoutException")
            self.exc.pack(side="left", padx=(4, 8))
            tk.Label(self.extra, text="Message", bg=PANEL).pack(side="left")
            self.msg = ttk.Entry(self.extra)
            self.msg.pack(side="left", fill="x", expand=True, padx=4)

    # -- actions (the engine runs them in the background)
    def _do(self, fn, *a, **kw) -> None:
        try:
            fn(*a, **kw)
        except self.e.WorkbenchError as ex:
            self.app.error(ex, self.win)

    def run(self) -> None:
        key, kw = self.outcome_key(), {}
        if self.system is not None:
            if not self.systems:
                return self.app.error(Exception("No system to pick for this task."), self.win)
            kw["system"] = self.systems[self.system.current()]
        if self.seconds is not None:
            kw["hang_s"] = int(self.seconds.get() or 30)
        if self.exc is not None:
            kw.update(exc_type=self.exc.get(), message=self.msg.get())
        self._do(self.pc.run, self.ref(), key, unattended=self.unattended.get(), **kw)
        return None

    def _ticket_box(self, text, t: dict) -> None:
        colour = AMBER_BG if t.get("action") == "add_me" else GREEN_BG
        text(t["message"], INK, bold=True, bg=colour)

    def ticket(self) -> None:
        from tkinter import simpledialog

        t = ((self.pc.snapshot().get("doc") or {}).get("ticket") or {})
        title = f"Add me to {t['key']}" if t.get("action") == "add_me" else "Raise ticket"
        comments = simpledialog.askstring(title, "Anything to add for Genie support? (optional)", parent=self.win)
        if comments is None:
            return
        self._do(self.pc.ticket, comments, "normal")

    def toggle_guard(self) -> None:
        if self.pc.guard_on:
            self._do(self.pc.stop_guard)
        else:  # the start-up check reads Genie Pulse's answer – off the window's thread
            threading.Thread(target=lambda: self._quiet(self.pc.start_guard), daemon=True).start()

    def _quiet(self, fn) -> None:
        try:
            fn()
        except Exception as ex:  # noqa: BLE001
            self.pc.error, self.pc.phase = f"{type(ex).__name__}: {ex}", "error"

    def load_mail(self) -> None:
        try:
            rows = self.e.mailbox(self.pc.user)
        except Exception:  # noqa: BLE001
            rows = []
        self.mail.delete(*self.mail.get_children())
        self._mails = {}
        for m in rows:
            iid = str(m["id"])
            self._mails[iid] = m
            status = {"preview": "Preview only", "skipped": "Preview only"}.get(m["status"], m["status"].capitalize())
            self.mail.insert("", "end", iid=iid, values=(m["at"][:19].replace("T", " "), status, m["subject"]))

    def show_mail(self) -> None:
        sel = self.mail.selection()
        m = self._mails.get(sel[0]) if sel else None
        self.mail_body.configure(state="normal")
        self.mail_body.delete("1.0", "end")
        if m:
            self.mail_body.insert("end", f"{m['subject']}\n\n{m['body']}")
        self.mail_body.configure(state="disabled")

    def check_fixes(self) -> None:
        threading.Thread(target=self._safe_check, daemon=True).start()

    def _safe_check(self) -> None:
        try:
            self.pc.check_fixes()
        except Exception:  # noqa: BLE001 – tried again at the next check
            pass

    def load_runs(self) -> None:
        try:
            rows = self.pc.runs()
        except Exception:  # noqa: BLE001
            rows = []
        self.runs.delete(*self.runs.get_children())
        for r in rows:
            self.runs.insert("", "end", values=(f"#{r['incident']}", r["at"][:19].replace("T", " "),
                                                f"{r['bot']} · {r['task']}", r["state"], r["title"]))

    # -- refresh from the engine's snapshot
    def tick(self) -> None:
        if not self.alive():
            return
        snap = self.pc.snapshot()
        lines = snap["lines"]
        if len(lines) != self._shown_lines or (lines and self._shown_lines == 0):
            self.log.configure(state="normal")
            self.log.delete("1.0", "end")
            self.log.insert("end", "\n".join(lines))
            self.log.see("end")
            self.log.configure(state="disabled")
            self._shown_lines = len(lines)
        if len(snap["notes"]) != self._notes_n or self._notes_n == 0:
            self.notes.delete(0, "end")
            for n in reversed(snap["notes"]):
                self.notes.insert("end", n)
            self._notes_n = len(snap["notes"])
        self._refresh_issues(snap)
        key = (snap["phase"], snap["busy"], snap["countdown"], repr(snap["doc"]), repr(snap["blocked"]), snap["error"],
               repr(snap.get("notice")), snap.get("focus"))
        if key != self._shown_key:
            self._shown_key = key
            self.render(snap)
            if not snap["busy"]:
                self.load_runs()
                self.load_mail()
        off = not snap.get("guard_on", True)
        self.run_btn.configure(state="disabled" if snap["busy"] else "normal")  # Run starts GenieGuard, like the wrapper
        self.power.configure(text="Start GenieGuard" if off else "Close bot & GenieGuard",
                             state="disabled" if snap["busy"] else "normal")
        self._ticks += 1
        waiting = not (snap.get("ticket") or {}).get("key") and (
            snap["phase"] == "ticket" or (snap.get("ticket") or {}).get("state") == "requested")
        every = self.TICKET_CHECK_S if waiting else self.FIX_CHECK_S  # waiting for a ticket number: every 5 s
        if self._ticks % int(every / 0.4) == 0 and not snap["busy"]:
            self.check_fixes()
        self.win.after(400, self.tick)

    def render(self, snap: dict) -> None:
        tk, ttk = self.app.tk, self.app.ttk
        for c in self.answer.winfo_children():
            c.destroy()
        self.answer.configure(bg="white")

        def text(s, fg=INK, bold=False, bg=None):
            lb = tk.Label(self.answer, text=s, bg=bg or self.answer["bg"], fg=fg, anchor="w", justify="left",
                          wraplength=700, font="{Segoe UI} 11 bold" if bold else FONT)
            lb.pack(fill="x", anchor="w")
            return lb

        def buttons():
            row = tk.Frame(self.answer, bg=self.answer["bg"])
            row.pack(fill="x", pady=(8, 0))
            return row

        p, doc = snap["phase"], snap.get("doc") or {}
        t = doc.get("ticket") or {}
        if p == "off":
            self.answer.configure(bg=PANEL)
            text("The bot and GenieGuard are closed on this PC", bold=True)
            text("Nothing is checked while GenieGuard is closed. Running any task starts GenieGuard again (as the "
                 "wrapper does): it first checks your open issues, then runs the task. No task is ever blocked.", MUTED)
            for i in snap.get("open_issues") or []:
                text(f"Open: {i['task']} · {i['status']}", MUTED)
            return
        if p == "idle":
            text("Pick a task and what should happen, then click Run.", MUTED)
        elif p == "running":
            text("The bot is running…", MUTED)
        elif p == "hang":
            self.answer.configure(bg=AMBER_BG)
            text(f"No log activity – GenieGuard stops the bot in {snap['countdown']} s", bold=True)
        elif p == "long":
            text(f"Busy, no new log line – still working ({snap['countdown']} s to go)", bold=True)
            text("The bot window says Not Responding, but the PC is busy (CPU), so GenieGuard does not stop it. It "
                 "reports a long run to Genie Pulse every few seconds (5 minutes in real life): L2 sees it under "
                 "Incidents → Long runs. Nothing is shown to the user.", MUTED)
        elif p == "waiting":
            text("Checking the problem…", bold=True)
            text("GenieGuard uploaded the failure; Genie Pulse is looking at the log.", MUTED)
        elif p == "notice":
            n = snap.get("notice") or {}
            self.answer.configure(bg=GREEN_BG if n.get("fix_ready") else AMBER_BG)
            text(f"{n.get('task', 'This task')} has an open issue", bold=True)
            text(n.get("status", ""))
            text("You can still run it. If it fails the same way you are already on the ticket – nothing to report.",
                 MUTED)
            row = buttons()
            ttk.Button(row, text="Run anyway", command=lambda: self._do(self.pc.run_anyway)).pack(side="left")
            ttk.Button(row, text="Check for update", command=self.check_updates).pack(side="left", padx=6)
            ttk.Button(row, text="Cancel", command=lambda: self._do(self.pc.close)).pack(side="right")
        elif p == "blocked":
            self.answer.configure(bg=AMBER_BG)
            b = snap["blocked"][0] if snap["blocked"] else {}
            text(f"{b.get('name', 'A system')} is down – the task was not started", bold=True)
            if b.get("message"):
                text(b["message"])
            row = buttons()
            ttk.Button(row, text="Wait", command=lambda: self._do(self.pc.close)).pack(side="left")
            ttk.Button(row, text="Run anyway", command=lambda: self._do(self.pc.run_anyway)).pack(side="left", padx=6)
        elif p in ("answer", "fix_ready", "no_answer"):
            if p == "fix_ready":
                self.answer.configure(bg=GREEN_BG)
            if p == "no_answer":
                text("No answer from Genie Pulse yet", bold=True)
                text("Is Genie Pulse reading the mailbox? The failure is uploaded and will be picked up.", MUTED)
            else:
                uv = doc.get("user_view") or {}
                text(doc.get("title", ""), bold=True)
                if uv.get("what"):
                    text(uv["what"])
                elif doc.get("message"):
                    text(doc["message"])
                if uv.get("who"):
                    text(uv["who"], MUTED)
                for n, s in enumerate(uv.get("steps") or doc.get("user_steps") or [], 1):
                    text(f"  {n}. {s}")
                if uv.get("next"):
                    text(uv["next"], MUTED)
                r = doc.get("rerun") or {}
                if p == "answer" and r.get("mode") == "on_recovery":
                    text("Rerun is offered when the system is back.", MUTED)
                if t.get("message") and (t.get("key") or t.get("state") == "requested"):
                    self._ticket_box(text, t)
                if snap.get("why_no_ticket"):
                    text(snap["why_no_ticket"], AMBER)
            if snap.get("decided"):
                text(f"Genie Pulse decided: {snap['decided']}", MUTED)
            row = buttons()
            if snap["can_rerun"] and _rerun_allowed(snap):
                ttk.Button(row, text="Rerun – it works", command=lambda: self._do(self.pc.rerun, True)).pack(side="left")
                ttk.Button(row, text="Rerun – fails again",
                           command=lambda: self._do(self.pc.rerun, False)).pack(side="left", padx=6)
            if p != "fix_ready" and snap["can_rerun"]:
                if t.get("action") == "add_me":
                    ttk.Button(row, text=f"Add me to {t['key']}", command=self.ticket).pack(side="left", padx=(0, 6))
                elif not t.get("key") and t.get("state") != "requested":
                    ttk.Button(row, text="Raise ticket…", command=self.ticket).pack(side="left", padx=(0, 6))
            ttk.Button(row, text="Close", command=lambda: self._do(self.pc.close)).pack(side="right")
        elif p == "unattended":
            text("Overnight run – no window was shown", bold=True)
            t = doc.get("ticket") or {}
            text(f"Genie Pulse's answer: {doc.get('title', '')}"
                 + (" · a ticket was requested automatically" if t.get("auto_submit") else ""), MUTED)
        elif p == "shadow":
            text("Shadow mode – the user sees nothing", bold=True)
            text("Switch Admin → Pilot control to Live to show answers.", MUTED)
        elif p == "done":
            self.answer.configure(bg=GREEN_BG)
            text("Run finished without errors", bold=True)
        elif p == "ticket":
            if t.get("key") and t.get("action") != "add_me":
                self.answer.configure(bg=GREEN_BG)
                text(t.get("message") or f"Ticket {t['key']}", bold=True)
            else:
                text(t.get("message") if t.get("state") == "requested" and t.get("message")
                     else "Ticket requested – waiting for the ticket number…", bold=True)
                if snap.get("why_no_ticket"):
                    text(snap["why_no_ticket"], AMBER)
            text("You can close the bot and GenieGuard now. You'll get an email when it's fixed; when you start "
                 "GenieGuard again it checks first.", MUTED)
            if snap.get("decided"):
                text(f"Genie Pulse decided: {snap['decided']}", MUTED)
            row = buttons()
            ttk.Button(row, text="Close bot & GenieGuard", command=self.toggle_guard).pack(side="left")
        elif p == "closed":
            text("Window closed", bold=True)
            text("GenieGuard keeps checking: when a fix is ready it shows up here.", MUTED)
        elif p == "error":
            self.answer.configure(bg=RED_BG)
            text("Something went wrong", bold=True)
            text(snap.get("error", ""))


def main(engine=None) -> None:
    engine = engine or _bootstrap()
    _dpi_aware()
    App(engine).root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:  # noqa: BLE001 – e.g. not DEV/UAT: say it in a box, not a traceback
        try:
            import tkinter as tk
            from tkinter import messagebox

            tk.Tk().withdraw()
            messagebox.showerror("GenieGuard workbench", f"{type(ex).__name__}: {ex}")
        except Exception:  # noqa: BLE001
            print(f"{type(ex).__name__}: {ex}", file=sys.stderr)
        sys.exit(1)
