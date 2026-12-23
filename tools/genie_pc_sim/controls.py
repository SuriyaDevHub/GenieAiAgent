"""Test controls – the presenter's panel. Sets up the PC so that the next run fails for a REAL reason, without the
audience seeing a "pick the outcome" list. Also runs the fake Pricing API the bots call.

  Pricing API      OK / slow (40 s, the bot gives up after 30) / 503 / down
  Bot build        good / defect (NullReferenceException while building an ICON record)
  Freeze the bot   at login / at the Pricing API call / while creating ICON records – a real hang
  Progress lines   the bot logs "Processed N / total" every 500 rows
  Input file       per user and task: normal (12 rows) / bad rows / large (20,000 rows ≈ 1 hour of work)
                   Open it in Excel (Excel locks it – the bot then fails) or lock it from here
"""

from __future__ import annotations

import http.server
import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


class FakeApi(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        mode = common.controls()["api"]
        if mode == "down":  # accepts the connection, then drops it – like a dead service behind a load balancer
            self.close_connection = True
            self.connection.close()
            return
        if mode == "slow":
            time.sleep(40)
        code = 503 if mode == "503" else 200
        body = b'{"status":"unavailable"}' if code == 503 else b'{"prices":[]}'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Controls:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Genie Bot PC simulator – test controls")
        self.root.geometry("600x600")
        self.c = common.controls()
        self.locks: dict[str, object] = {}
        f = tk.Frame(self.root)
        f.pack(fill="both", expand=True, padx=16, pady=12)
        tk.Label(f, text="Test controls", font=("Segoe UI", 15, "bold")).pack(anchor="w")
        tk.Label(f, text="Set the PC up before the user starts a task. The audience only sees the bot, GenieGuard and "
                         "the Genie Pulse console.", fg="#555", wraplength=560, justify="left").pack(anchor="w")

        self.api = self.radio(f, "Pricing API (fake, on this PC)", "api",
                              [("OK", "ok"), ("Slow (40 s)", "slow"), ("503 Service Unavailable", "503"), ("Down", "down")])
        self.build = self.radio(f, "Bot build", "build", [("Good", "good"), ("Defect (NullReferenceException)", "defect")])
        self.freeze = self.radio(f, "Freeze the bot (real hang – GenieGuard stops it after the hang limit)", "freeze_at",
                                 [("No", ""), ("At login", "login"), ("At the Pricing API call", "pricing"),
                                  ("While creating ICON records", "icon")])
        self.progress = tk.BooleanVar(value=self.c["progress_lines"])
        ttk.Checkbutton(f, text='Bot logs progress ("Processed N / total" every 500 rows)', variable=self.progress,
                        command=self.save).pack(anchor="w", pady=(8, 0))

        tk.Label(f, text="Input file of a downloaded task", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(14, 0))
        self.task = ttk.Combobox(f, state="readonly", width=70, postcommand=self.load_tasks)
        self.task.pack(anchor="w")
        row = tk.Frame(f)
        row.pack(anchor="w", pady=4)
        for label, kind in (("Normal (12 rows)", "normal"), ("Bad rows", "bad"), ("Large (20,000 rows ≈ 1 h)", "large")):
            ttk.Button(row, text=label, command=lambda k=kind: self.set_input(k)).pack(side="left", padx=(0, 6))
        row2 = tk.Frame(f)
        row2.pack(anchor="w")
        ttk.Button(row2, text="Open in Excel", command=self.open_excel).pack(side="left", padx=(0, 6))
        ttk.Button(row2, text="Lock / unlock (no Excel)", command=self.toggle_lock).pack(side="left")
        self.info = tk.Label(f, text="", fg="#555", wraplength=560, justify="left")
        self.info.pack(anchor="w", pady=8)
        self.load_tasks()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", common.API_PORT), FakeApi)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.root.protocol("WM_DELETE_WINDOW", lambda: (srv.shutdown(), self.root.destroy()))

    def radio(self, f, title: str, key: str, options) -> tk.StringVar:
        tk.Label(f, text=title, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(10, 0))
        v = tk.StringVar(value=self.c[key])
        row = tk.Frame(f)
        row.pack(anchor="w")
        for label, val in options:
            ttk.Radiobutton(row, text=label, value=val, variable=v, command=self.save).pack(side="left", padx=(0, 8))
        return v

    def save(self) -> None:
        self.c.update(api=self.api.get(), build=self.build.get(), freeze_at=self.freeze.get(),
                      progress_lines=bool(self.progress.get()))
        common.save_controls(self.c)

    def load_tasks(self) -> None:
        found = sorted(p.parent for p in common.ROOT.glob("452*/Tasks/*/*/task.json"))
        self.folders = found
        self.task["values"] = [f"{p.parents[2].name} · {p.parent.name} · {p.name} · input: "
                               f"{common.input_kind(p / 'Input.csv')}" for p in found]
        if found and self.task.current() < 0:
            self.task.current(0)
        if not found:
            self.info.config(text="No task downloaded yet – start one from the Genie Bot window first.")

    def selected(self) -> Path | None:
        i = self.task.current()
        return self.folders[i] / "Input.csv" if 0 <= i < len(self.folders) else None

    def set_input(self, kind: str) -> None:
        p = self.selected()
        if p is None:
            return
        try:
            rows = common.write_input(p, kind)
        except PermissionError:
            messagebox.showerror("Test controls", "The input file is open or locked – close Excel / unlock it first.")
            return
        self.info.config(text=f"{p.parent.name}: input now {kind} ({rows} rows).")
        self.load_tasks()

    def open_excel(self) -> None:
        p = self.selected()
        if p is None:
            return
        if sys.platform != "win32":
            messagebox.showinfo("Test controls", "Opening in Excel is for Windows. Use 'Lock' here instead.")
            return
        os.startfile(p)  # noqa: S606 – Excel keeps it locked until it is closed
        self.info.config(text="Opened in Excel – leave it open: the bot's next run cannot read it. Close Excel to fix.")

    def toggle_lock(self) -> None:
        p = self.selected()
        if p is None:
            return
        key = str(p)
        if key in self.locks:
            fh = self.locks.pop(key)
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, max(1, p.stat().st_size))
            fh.close()
            self.info.config(text=f"{p.parent.name}: input unlocked.")
            return
        if sys.platform != "win32":
            messagebox.showinfo("Test controls", "Locking a file like Excel does needs Windows.")
            return
        import msvcrt

        fh = p.open("r+b")
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, max(1, p.stat().st_size))
        self.locks[key] = fh
        self.info.config(text=f"{p.parent.name}: input locked, as if a colleague had it open. Click again to unlock.")


if __name__ == "__main__":
    Controls().root.mainloop()
