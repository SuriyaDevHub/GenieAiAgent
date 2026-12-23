"""The Genie Bot wrapper, as the user sees it: sign in, pick a task from your menu, start it.

GenieBot.bat starts this window. "Start task" downloads the task into its folder (the bot program, task.json and the
input file) and hands it to the user's GenieGuard, which starts the bot and watches it – exactly the chain on a real
PC. One GenieGuard per signed-in user watches every task they start; several different tasks can run at once, the
same task only once. With GenieGuard off it starts the bot directly: today's behaviour, for comparison.

Users and their task menus come from Genie Pulse (the test users set up in the workbench, 452xxxx only).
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

    # ── screen 2: the task menu ────────────────────────────────────────────────────────────────────
    def menu(self, name: str) -> None:
        self.clear()
        f = self.frame
        top = tk.Frame(f)
        top.pack(fill="x")
        tk.Label(top, text="Genie Bot", font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Button(top, text="Sign out", command=self.sign_out).pack(side="right")
        ttk.Button(top, text="Refresh tasks", command=lambda: self.refresh_tasks(name)).pack(side="right", padx=6)
        tk.Label(f, text=f"{name} ({self.user}) · Genie Pulse {self.env}", fg="#555").pack(anchor="w", pady=(0, 12))
        if not self.tasks:
            tk.Label(f, text="No tasks are allocated to you. Add tasks to this user in the workbench.").pack(anchor="w")
            return
        tk.Label(f, text="Your tasks").pack(anchor="w")
        self.pick = ttk.Combobox(f, state="readonly", width=60, values=[f"{t['bot']} · {t['task']}" for t in self.tasks])
        self.pick.current(0)
        self.pick.pack(anchor="w")
        self.unattended = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Overnight run (unattended – no windows)", variable=self.unattended).pack(anchor="w", pady=4)
        self.guard_on = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="Start with GenieGuard (switch off to see today's behaviour)",
                        variable=self.guard_on).pack(anchor="w")
        self.start_btn = ttk.Button(f, text="Start task", command=self.start)
        self.start_btn.pack(anchor="w", pady=10)
        self.pick.bind("<<ComboboxSelected>>", lambda _e: self.tick(once=True))
        # FR-20 / FR-23: what GenieGuard would show when the wrapper starts – open failures and fixes that are ready
        for o in common.open_failures(self.s["pulse_url"], self.key, self.user).get("tasks", []):
            fix = o.get("phase") == "fix_ready"
            tk.Label(f, text=f"{'✔ Fix ready' if fix else 'Open issue'} – {o.get('task', '')}: {o.get('message', '')}",
                     fg="#107c10" if fix else "#9a6700", wraplength=520, justify="left").pack(anchor="w")
        tk.Label(f, text="Running now", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(10, 0))
        self.runs = tk.Listbox(f, height=8, width=70)
        self.runs.pack(anchor="w", fill="x")
        if getattr(self, "_tick_id", None):
            self.root.after_cancel(self._tick_id)
        self._tick_id = self.root.after(2000, self.tick)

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

    def running(self) -> dict[str, str]:
        """task label → what it is doing, for this user: tasks GenieGuard watches and bots started without it."""
        out = {f"{r['bot']} · {r['task']}": r.get("state", "running") for r in common.guard_running(self.user)}
        for p, _label, key in self.procs:
            if p.poll() is None and key not in out:
                out[key] = "running (no GenieGuard)"
        return out

    def start(self) -> None:
        t = self.tasks[self.pick.current()]
        key = f"{t['bot']} · {t['task']}"
        if key in self.running():
            messagebox.showinfo("Genie Bot", f"{t['task']} is already running. Wait for it to finish, then start it "
                                             "again.", parent=self.root)
            return
        folder = common.task_dir(self.user, t["bot"], t["task"])
        self.download(folder, t)
        mode = "unattended" if self.unattended.get() else "attended"
        common.write_json(folder / "task.json", {"bot": t["bot"], "task": t["task"], "user": self.user, "mode": mode,
                                                 "version": "4.2.1", "input": "Input.csv"})
        env = {**os.environ, "GENIE_PULSE_URL": self.s["pulse_url"], "GENIE_SIM_KEY": self.key}
        py = Path(sys.executable)
        pyw = py.with_name("pythonw.exe") if py.with_name("pythonw.exe").exists() else py
        if self.guard_on.get():  # hand the task to this user's GenieGuard; start it first if it is not running
            common.write_json(common.guard_dir(self.user) / "requests" / f"{time.time_ns()}.json",
                              {"bot": t["bot"], "task": t["task"], "task_dir": str(folder), "mode": mode})
            self.guard_cmd = ([str(pyw), str(common.HERE / "genieguard.py"), "--user", self.user], env)
            self.ensure_guard()
        else:  # today: the bot alone
            p = subprocess.Popen([str(pyw), str(common.HERE / "bot.py"), "--task-dir", str(folder)], env=env,  # noqa: S603
                                 cwd=folder)
            self.procs.append([p, f"{key} · no GenieGuard · {mode}", key])
        self.root.after(1500, lambda: self.tick(once=True))

    @staticmethod
    def download(folder: Path, t: dict) -> None:
        """The task's files in its folder (the real wrapper also downloads the bot's .exe; the simulator runs its one
        bot program from its own folder instead – no code is copied to or run from a download folder)."""
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("bot.py", "common.py"):  # copies left by older versions of the simulator
            (folder / name).unlink(missing_ok=True)
        if not (folder / "Input.csv").exists():
            common.write_input(folder / "Input.csv", "normal")

    def ensure_guard(self) -> bool:
        """Start this user's GenieGuard when it is not running; True when it had to be (re)started."""
        if common.guard_alive(self.user) or (self.guard is not None and self.guard.poll() is None):
            return False
        cmd, env = self.guard_cmd
        self.guard = subprocess.Popen(cmd, env=env, cwd=common.HERE)  # noqa: S603 – the simulator's own program
        return True

    def detail_note(self, text: str) -> None:
        messagebox.showinfo("Genie Bot", text, parent=self.root)

    def tick(self, once: bool = False) -> None:
        if not hasattr(self, "runs") or not self.runs.winfo_exists():
            return
        waiting = list((common.guard_dir(self.user) / "requests").glob("*.json")) if self.user else []
        if waiting and getattr(self, "guard_cmd", None) and min(time.time() - w.stat().st_mtime for w in waiting) > 8:
            if self.ensure_guard():  # a task handed over but nobody picked it up
                self.detail_note("GenieGuard was not running – restarting it")
        now = self.running()
        self.runs.delete(0, "end")
        for key, state in sorted(now.items()):
            self.runs.insert("end", f"{key}  –  {state}")
        if not now:
            self.runs.insert("end", "Nothing running.")
        t = self.tasks[self.pick.current()] if self.tasks else None
        busy = t is not None and f"{t['bot']} · {t['task']}" in now
        self.start_btn.config(state="disabled" if busy else "normal", text="Already running" if busy else "Start task")
        if not once:
            self._tick_id = self.root.after(2000, self.tick)


def main() -> None:
    Wrapper().root.mainloop()


if __name__ == "__main__":
    main()
