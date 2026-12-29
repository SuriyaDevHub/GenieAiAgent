"""The Genie Bot wrapper, as the user sees it: sign in, pick a BOT from your list, open it.

GenieBot.bat starts this window. "Open bot" copies the bot's files into its folder (C:\\GenieBot\\<bot> on a real PC;
the user's own profile here) and hands the bot to the user's GenieGuard, which starts it and watches it. The bot then
shows its own task list: the user picks a task there and runs it, then maybe another. The same bot may be opened twice
(a different task in each window). With GenieGuard off it starts the bot directly: today's behaviour, for comparison.

When the user presses Rerun in a GenieGuard answer window, GenieGuard relaunches this window with a note: open the bot
and pick the task again. Users and their bots and tasks come from Genie Pulse (test users 452xxxx only).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


class Wrapper:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Genie Bot")
        self.root.geometry("560x520")
        self.s = common.settings()
        self.key = common.load_key()
        self.user, self.tasks, self.procs = "", [], []
        self.guard: subprocess.Popen | None = None
        self.guard_cmd: tuple[list[str], dict] | None = None
        self.frame = tk.Frame(self.root)
        self.frame.pack(fill="both", expand=True, padx=18, pady=14)
        self.sign_in()
        auto = sys.argv[sys.argv.index("--user") + 1] if "--user" in sys.argv[:-1] else ""
        if auto and self.key:  # relaunched by GenieGuard for a rerun: same user, saved key
            self.e_user.delete(0, "end")
            self.e_user.insert(0, auto)
            self.do_sign_in()

    def clear(self) -> None:
        for w in self.frame.winfo_children():
            w.destroy()

    # ── screen 1: sign in ──────────────────────────────────────────────────────────────────────────
    def sign_in(self) -> None:
        self.clear()
        f = self.frame
        tk.Label(f, text="Genie Bot", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        tk.Label(f, text="Test PC – simulator (DEV / UAT)", fg="#a4262c").pack(anchor="w", pady=(0, 14))
        self.e_url = self.field(f, "Genie Pulse address", self.s["pulse_url"])
        self.e_key = self.field(f, "Simulator key (Admin → Pilot control → PC simulator, valid 12 hours)", self.key, show="•")
        self.e_user = self.field(f, "Employee number (test users 452xxxx)", self.s.get("last_user", ""))
        self.msg = tk.Label(f, text="", fg="#a4262c", wraplength=500, justify="left")
        self.msg.pack(anchor="w", pady=6)
        ttk.Button(f, text="Sign in", command=self.do_sign_in).pack(anchor="w")

    @staticmethod
    def field(f, label: str, value: str, show: str = "") -> ttk.Entry:
        tk.Label(f, text=label).pack(anchor="w", pady=(8, 0))
        e = ttk.Entry(f, width=64, show=show)
        e.insert(0, value)
        e.pack(anchor="w")
        return e

    def do_sign_in(self) -> None:
        url, key, user = self.e_url.get().strip(), self.e_key.get().strip(), self.e_user.get().strip()
        if not common.USER_RE.match(user):
            self.msg.config(text="Use a test employee number 452xxxx.")
            return
        try:
            hello = common.hello(url, key)
        except common.PulseError as e:
            self.msg.config(text=str(e))
            return
        me = next((u for u in hello["users"] if u["user"] == user), None)
        if me is None:
            self.msg.config(text=f"{user} is not a test user in Genie Pulse. Add it in the workbench (Users) with its tasks.")
            return
        self.s.update(pulse_url=url, last_user=user)
        common.save_settings(self.s)
        common.ROOT.mkdir(parents=True, exist_ok=True)
        common.save_key(key)
        self.key, self.user, self.tasks, self.env = key, user, me["tasks"], hello["env"]
        self.menu(me.get("name", user))

    # ── screen 2: the bot list ─────────────────────────────────────────────────────────────────────
    def bots(self) -> dict[str, list[str]]:
        """bot → the user's tasks in it, from the task menu in Genie Pulse."""
        out: dict[str, list[str]] = {}
        for t in self.tasks:
            out.setdefault(t["bot"], []).append(t["task"])
        return out

    def menu(self, name: str) -> None:
        self.clear()
        self.name = name
        f = self.frame
        top = tk.Frame(f)
        top.pack(fill="x")
        tk.Label(top, text="Genie Bot", font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Button(top, text="Sign out", command=self.sign_out).pack(side="right")
        ttk.Button(top, text="Refresh", command=lambda: self.refresh_tasks(name)).pack(side="right", padx=6)
        tk.Label(f, text=f"{name} ({self.user}) · Genie Pulse {self.env}", fg="#555").pack(anchor="w", pady=(0, 8))
        self.note = tk.Label(f, text="", fg="#0f6cbd", wraplength=520, justify="left", font=("Segoe UI", 10, "bold"))
        self.note.pack(anchor="w")
        bots = self.bots()
        if not bots:
            tk.Label(f, text="No bots are allocated to you. Add tasks to this user in Test controls → Users & tasks.").pack(anchor="w")
            return
        tk.Label(f, text="Your bots").pack(anchor="w")
        self.bot_names = sorted(bots)
        self.pick = tk.Listbox(f, height=min(6, len(self.bot_names)), exportselection=False, width=64)
        for b in self.bot_names:
            n = len(bots[b])
            self.pick.insert("end", f"{b}   ({n} task{'s' if n != 1 else ''}: {', '.join(bots[b][:3])}{'…' if n > 3 else ''})")
        self.pick.selection_set(0)
        self.pick.pack(anchor="w", fill="x")
        self.pick.bind("<Double-Button-1>", lambda _e: self.start())
        self.unattended = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Overnight run (unattended – no windows)", variable=self.unattended).pack(anchor="w", pady=4)
        self.guard_on = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="Start with GenieGuard (switch off to see today's behaviour)",
                        variable=self.guard_on).pack(anchor="w")
        self.start_btn = ttk.Button(f, text="Open bot", command=self.start)
        self.start_btn.pack(anchor="w", pady=10)
        # FR-20 / FR-23: what GenieGuard would show when the wrapper starts – open failures and fixes that are ready
        for o in common.open_failures(self.s["pulse_url"], self.key, self.user).get("tasks", []):
            fix = o.get("phase") == "fix_ready"
            tk.Label(f, text=f"{'✔ Fix ready' if fix else 'Open issue'} – {o.get('bot', '')} · {o.get('task', '')}: "
                     f"{o.get('message', '')}", fg="#107c10" if fix else "#9a6700", wraplength=520,
                     justify="left").pack(anchor="w")
        tk.Label(f, text="Open bots", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(10, 0))
        self.runs = tk.Listbox(f, height=7, width=70)
        self.runs.pack(anchor="w", fill="x")
        if getattr(self, "_tick_id", None):
            self.root.after_cancel(self._tick_id)
        self._tick_id = self.root.after(1000, self.tick)

    def refresh_tasks(self, name: str) -> None:
        """The task menu again from Genie Pulse – after a tester changed this user's tasks in Test controls."""
        try:
            me = next((u for u in common.hello(self.s["pulse_url"], self.key)["users"] if u["user"] == self.user), None)
        except common.PulseError as e:
            messagebox.showwarning("Genie Bot", str(e)[:300])
            return
        self.tasks = (me or {}).get("tasks", [])
        self.menu((me or {}).get("name", name))

    def sign_out(self) -> None:
        if self.user and common.guard_alive(self.user):  # GenieGuard ends with the session (running tasks finish first)
            common.write_json(common.guard_dir(self.user) / "stop", {"at": time.time()})
        common.forget_key()
        self.key = ""
        self.sign_in()

    def running(self) -> list[str]:
        """One line per open bot window: bot · the task it is running, or 'at its task list'."""
        out = []
        for r in common.guard_running(self.user):
            what = f"{r['task']} – {r.get('state', 'running')}" if r.get("task") else "at its task list"
            out.append(f"{r['bot']} (window {r.get('window', 1)}) · {what}")
        for p, label in self.procs:
            if p.poll() is None:
                out.append(f"{label} · no GenieGuard")
        return out

    def start(self) -> None:
        sel = self.pick.curselection()
        bot = self.bot_names[sel[0] if sel else 0]
        folder = common.bot_dir(self.user, bot)
        mode = "unattended" if self.unattended.get() else "attended"
        env = {**os.environ, "GENIE_PULSE_URL": self.s["pulse_url"], "GENIE_SIM_KEY": self.key}
        py = Path(sys.executable)
        pyw = py.with_name("pythonw.exe") if py.with_name("pythonw.exe").exists() else py
        self.guard_cmd = ([str(pyw), str(common.HERE / "genieguard.py"), "--user", self.user], env)
        wlog = common.WrapperLog(self.env, bot, self.user)
        if self.guard_on.get():  # as today: the wrapper starts GenieGuard – before the download, so it sees a failure
            self.ensure_guard()
        wlog.line("INFO", f"Downloading bot {bot} from the Genie server")
        if not all(t.get("bot_allowed", True) for t in self.tasks if t["bot"] == bot):
            wlog.line("ERROR", f"Genie.Wrapper.BotAccessException: Bot download refused – user is not entitled to bot "
                               f"'{bot}' (403 Forbidden).",
                      ["at Genie.Wrapper.Downloader.GetBot(String bot) in Downloader.cs:line 58",
                       "at Genie.Wrapper.MainForm.OpenBot_Click(Object sender, EventArgs e) in MainForm.cs:line 112"])
            wlog.close()
            wlog.upload(self.s["pulse_url"], self.key, bot, self.user)
            self.note.config(text=f"Download failed – the {bot} bot could not be downloaded.", fg="#b00020")
            messagebox.showerror("Genie Bot", f"Download failed.\n\nThe {bot} bot could not be downloaded from the Genie "
                                              "server.")
            return
        self.copy_bot(folder, bot, self.bots()[bot], mode)
        wlog.line("INFO", f"Bot {bot} copied to the local bot folder")
        wlog.line("INFO", f"Starting bot {bot}")
        wlog.close()
        wlog.upload(self.s["pulse_url"], self.key, bot, self.user)
        if self.guard_on.get():  # hand the bot to this user's GenieGuard; start it first if it is not running
            common.write_json(common.guard_dir(self.user) / "requests" / f"{time.time_ns()}.json",
                              {"kind": "bot", "bot": bot, "bot_dir": str(folder), "mode": mode})
            self.ensure_guard()
        else:  # today: the bot alone
            p = subprocess.Popen([str(pyw), str(common.HERE / "bot.py"), "--bot-dir", str(folder)], env=env,  # noqa: S603
                                 cwd=folder)
            self.procs.append([p, bot])
        self.note.config(text="")
        self.root.after(1500, lambda: self.tick(once=True))

    def copy_bot(self, folder: Path, bot: str, tasks: list[str], mode: str) -> None:
        """'Copy' the bot to its folder: bot.json (name, version, the user's tasks). The real wrapper copies the bot's
        .exe and files; the simulator runs its one bot program from its own folder instead – no code is copied to or
        run from the bot folder. The mode is per window, so it goes with the start request too."""
        folder.mkdir(parents=True, exist_ok=True)
        mine = [t for t in self.tasks if t["bot"] == bot]
        # FR-32 test case: no access to the bot → the bot download fails; no access to a task → its download fails
        common.write_json(folder / "bot.json", {"bot": bot, "user": self.user, "version": "4.2.1", "tasks": tasks,
                                                "mode": mode,
                                                "no_access_tasks": [t["task"] for t in mine if not t.get("allowed", True)]})

    def ensure_guard(self) -> bool:
        """Start this user's GenieGuard when it is not running; True when it had to be (re)started."""
        if common.guard_alive(self.user) or (self.guard is not None and self.guard.poll() is None):
            return False
        cmd, env = self.guard_cmd
        self.guard = subprocess.Popen(cmd, env=env, cwd=common.HERE)  # noqa: S603 – the simulator's own program
        return True

    def tick(self, once: bool = False) -> None:
        if not hasattr(self, "runs") or not self.runs.winfo_exists():
            return
        waiting = list((common.guard_dir(self.user) / "requests").glob("*.json")) if self.user else []
        if waiting and getattr(self, "guard_cmd", None) and min(time.time() - w.stat().st_mtime for w in waiting) > 8:
            self.ensure_guard()  # a bot handed over but nobody picked it up
        if self.user:  # GenieGuard relaunches the wrapper for a rerun only when it isn't open
            common.write_json(common.guard_dir(self.user) / "wrapper.json", {"at": time.time()})
        self.rerun_check()
        now = self.running()
        self.runs.delete(0, "end")
        for line in now:
            self.runs.insert("end", line)
        if not now:
            self.runs.insert("end", "No bot is open.")
        if not once:
            self._tick_id = self.root.after(1500, self.tick)

    def rerun_check(self) -> None:
        """Rerun in GenieGuard: open the bot and pick the task again (the bot's own task list decides the task)."""
        p = common.rerun_note(self.user)
        doc = common.read_json(p, None)
        if not doc:
            return
        p.unlink(missing_ok=True)
        if doc.get("bot") in getattr(self, "bot_names", []):
            self.pick.selection_clear(0, "end")
            self.pick.selection_set(self.bot_names.index(doc["bot"]))
        open_now = any(r["bot"] == doc.get("bot") for r in common.guard_running(self.user))
        self.note.config(text=f"Run {doc.get('task')} again: " + (
            f"pick it in the open {doc.get('bot')} window, or press Open bot for a new one." if open_now else
            f"press Open bot, then pick {doc.get('task')} in the {doc.get('bot')} task list."))
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(800, lambda: self.root.attributes("-topmost", False))


def main() -> None:
    Wrapper().root.mainloop()


if __name__ == "__main__":
    main()
