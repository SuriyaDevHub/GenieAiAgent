"""The Genie Bot wrapper, as the user sees it: sign in, pick a task from your menu, start it.

GenieBot.bat starts this window. "Start task" downloads the task into its folder (the bot program, task.json and the
input file) and starts GenieGuard, which starts the bot and watches it – exactly the chain on a real PC. With
GenieGuard off it starts the bot directly: today's behaviour, for comparison.

Users and their task menus come from Genie Pulse (the test users set up in the workbench, 452xxxx only).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

KEY_FILE = common.ROOT / ".simkey"  # a 12-hour test key; deleted with "Sign out"


class Wrapper:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Genie Bot")
        self.root.geometry("560x520")
        self.s = common.settings()
        self.key = KEY_FILE.read_text("utf-8").strip() if KEY_FILE.exists() else ""
        self.user, self.tasks, self.procs = "", [], []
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
        self.e_gg = self.field(f, "GenieGuard.exe (built from tools/genie_pc_sim/GenieGuardApp)", self.s["genieguard"])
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
        self.s.update(pulse_url=url, last_user=user, genieguard=self.e_gg.get().strip())
        common.save_settings(self.s)
        common.ROOT.mkdir(parents=True, exist_ok=True)
        KEY_FILE.write_text(key, "utf-8")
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
        ttk.Button(f, text="Start task", command=self.start).pack(anchor="w", pady=10)
        # FR-20 / FR-23: what GenieGuard would show when the wrapper starts – open failures and fixes that are ready
        for o in common.open_failures(self.s["pulse_url"], self.key, self.user).get("tasks", []):
            fix = o.get("phase") == "fix_ready"
            tk.Label(f, text=f"{'✔ Fix ready' if fix else 'Open issue'} – {o.get('task', '')}: {o.get('message', '')}",
                     fg="#107c10" if fix else "#9a6700", wraplength=520, justify="left").pack(anchor="w")
        tk.Label(f, text="Started from this window", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(10, 0))
        self.runs = tk.Listbox(f, height=8, width=70)
        self.runs.pack(anchor="w", fill="x")
        self.root.after(2000, self.tick)

    def sign_out(self) -> None:
        KEY_FILE.unlink(missing_ok=True)
        self.key = ""
        self.sign_in()

    def start(self) -> None:
        t = self.tasks[self.pick.current()]
        folder = common.task_dir(self.user, t["bot"], t["task"])
        self.download(folder, t)
        mode = "unattended" if self.unattended.get() else "attended"
        common.write_json(folder / "task.json", {"bot": t["bot"], "task": t["task"], "user": self.user, "mode": mode,
                                                 "version": "4.2.1", "input": "Input.csv"})
        env = {**os.environ, "GENIE_PULSE_URL": self.s["pulse_url"], "GENIE_SIM_KEY": self.key}
        py = Path(sys.executable)
        pyw = py.with_name("pythonw.exe") if py.with_name("pythonw.exe").exists() else py
        bot_cmd = [str(pyw), str(folder / "bot.py"), "--task-dir", str(folder)]
        if self.guard_on.get():
            gg = Path(self.s["genieguard"])
            if not gg.exists():
                messagebox.showerror("Genie Bot", f"GenieGuard not found at {gg}.\nBuild it with build_genieguard.bat, "
                                                  "or untick 'Start with GenieGuard'.")
                return
            args = subprocess.list2cmdline(bot_cmd[1:])
            cmd = [str(gg), "--mailbox", f"pulse:{self.s['pulse_url']}", "--bot", t["bot"], "--task", t["task"],
                   "--user", self.user, "--exe", bot_cmd[0], "--args", args, "--log-dir", str(folder), "--mode", mode]
        else:
            cmd = bot_cmd
        p = subprocess.Popen(cmd, env=env, cwd=folder)  # noqa: S603 – our own programs
        label = f"{t['bot']} · {t['task']} · {'GenieGuard' if self.guard_on.get() else 'no GenieGuard'} · {mode}"
        self.procs.append([p, label])
        self.tick()

    @staticmethod
    def download(folder: Path, t: dict) -> None:
        """What the wrapper does today: copy the task's program and files into its folder on C:."""
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("bot.py", "common.py"):
            shutil.copy2(common.HERE / name, folder / name)
        if not (folder / "Input.csv").exists():
            common.write_input(folder / "Input.csv", "normal")

    def tick(self) -> None:
        if not hasattr(self, "runs") or not self.runs.winfo_exists():
            return
        self.runs.delete(0, "end")
        for p, label in self.procs[-8:]:
            rc = p.poll()
            self.runs.insert("end", f"{'running' if rc is None else f'ended ({rc})':>12}   {label}")
        self.root.after(2000, self.tick)


def main() -> None:
    Wrapper().root.mainloop()


if __name__ == "__main__":
    main()
