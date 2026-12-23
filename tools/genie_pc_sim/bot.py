"""A fake Genie bot: its own process and window, doing its work on the UI thread like the real WinForms bots.

Started by GenieGuard (or by the wrapper when GenieGuard is off) with --task-dir. It reads task.json and the input file
in that folder, writes its log there line by line in the real format, calls the fake Pricing API, "creates ICON
records" and – at the end of the run, as today – uploads its log to the simulator's BOT_LOG folder in Genie Pulse.
Nothing is decided in advance: failures come from what happens on the PC (see controls.py):

  input file open in Excel / locked   → System.IO.IOException … being used by another process
  Pricing API 503 / down / slow       → System.Net.WebException / System.TimeoutException naming the Pricing API
  input with bad rows                 → [WARNING] [DATA] lines, partial success (exit code 2)
  large input (20,000 rows)           → an hour of real CPU work with no new log line: a long run
  bot build "defect"                  → System.NullReferenceException while building an ICON record
  freeze at a step                    → the UI thread blocks, no CPU, no log: a real hang (Not Responding)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import tkinter as tk
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from tkinter import ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


class BotError(Exception):
    def __init__(self, text: str, stack: list[str]):
        super().__init__(text)
        self.text, self.stack = text, stack


class Bot:
    def __init__(self, folder: Path):
        self.folder = folder
        self.cfg = json.loads((folder / "task.json").read_text("utf-8"))
        self.ctl = common.controls()
        self.bot, self.task, self.user = self.cfg["bot"], self.cfg["task"], self.cfg["user"]
        self.ns = "".join(ch for ch in self.bot if ch.isalnum()) or "Bot"
        self.started = datetime.now()
        self.log_path = folder / common.log_name(self.user, self.started)
        self.log = self.log_path.open("w", encoding="utf-8")
        self.warnings = 0
        self.code = 0

        self.root = tk.Tk()
        self.root.title(f"{self.bot} Bot – {self.task}")
        self.root.geometry("520x260")
        self.root.protocol("WM_DELETE_WINDOW", lambda: None)  # like the real bots: it closes itself when done
        tk.Label(self.root, text=f"{self.bot} Bot", font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=16, pady=(14, 0))
        tk.Label(self.root, text=f"Task: {self.task}   ·   User: {self.user}   ·   {self.cfg.get('mode', 'attended')}",
                 fg="#555").pack(anchor="w", padx=16)
        self.status = tk.Label(self.root, text="Starting…", font=("Segoe UI", 11), anchor="w")
        self.status.pack(fill="x", padx=16, pady=(18, 6))
        self.bar = ttk.Progressbar(self.root, mode="determinate", maximum=100)
        self.bar.pack(fill="x", padx=16)
        self.detail = tk.Label(self.root, text="", fg="#555", anchor="w")
        self.detail.pack(fill="x", padx=16, pady=6)
        self.root.after(400, self.run)

    # ── the log (flushed per line: GenieGuard reads it while the bot runs) ──────────────────────
    def line(self, level: str, text: str, stack: list[str] | None = None) -> None:
        lvl = "WARNING] [DATA" if level == "DATA" else level
        self.log.write(f"{common.stamp(datetime.now())}\t[{lvl}] : {text};\n")
        for s in stack or []:
            self.log.write(f"   {s}\n")
        self.log.flush()

    def step(self, text: str, pct: int | None = None, wait: float = 1.2) -> None:
        self.line("INFO", text)
        self.status.config(text=text)
        if pct is not None:
            self.bar["value"] = pct
        self.pump(wait)
        if self.ctl["freeze_at"] and text.lower().startswith(self.FREEZE.get(self.ctl["freeze_at"], "\0")):
            self.freeze()

    FREEZE = {"login": "logging in", "pricing": "calling", "icon": "creating icon"}

    def pump(self, seconds: float) -> None:
        """Between steps the bot lets its window repaint – like Application.DoEvents()."""
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            time.sleep(0.05)

    def freeze(self) -> None:
        """A real hang: the UI thread waits forever (a dead lock in the real bots) – no CPU, no log, Not Responding."""
        while True:
            time.sleep(3600)

    # ── the task ──────────────────────────────────────────────────────────────────────────────────
    def run(self) -> None:
        try:
            self.work()
        except BotError as e:
            self.line("ERROR", e.text, e.stack)
            self.status.config(text="The task stopped with an error.", fg="#b00020")
            self.code = 1
        except Exception as e:  # noqa: BLE001 – a bug in the simulator itself still ends like a bot crash
            self.line("ERROR", f"System.Exception: {type(e).__name__}: {e}", [f"at Genie.{self.ns}.Runner.Run()"])
            self.code = 1
        self.finish()

    def work(self) -> None:
        c = self.cfg
        for t in (f"{self.bot} PROD Bot triggered", f"Version : Ver. {c.get('version', '4.2.1')}", f"Task : {self.task}",
                  f"Logged in user : {self.user}", f"Run mode : {c.get('mode', 'attended')}"):
            self.line("INFO", t)
        self.step("Logging in to ICON", 5)
        self.step("ICON login successful", 10)

        inp = self.folder / c["input"]
        self.step(f"Opening input file {c['input']}", 15)
        rows = self.read_input(inp)
        self.step(f"Input rows found: {len(rows)}", 20, wait=0.6)

        self.step("Calling Pricing API for today's prices", 25)
        self.call_pricing()
        self.step("Pricing API answered", 30, wait=0.4)

        good = []
        for n, r in enumerate(rows, start=1):
            if not r.get("ISIN"):
                self.line("DATA", f"Row {n}: ISIN missing – row skipped")
                self.warnings += 1
                continue
            try:
                float(r.get("Coupon", ""))
            except ValueError:
                self.line("DATA", f"Row {n}: coupon '{r.get('Coupon', '')}' is not a number – row skipped")
                self.warnings += 1
                continue
            good.append(r)

        self.step(f"Processing {len(good)} rows", 35, wait=0.6)
        self.process(good)
        self.step("Creating ICON records", 85)
        out = common.ROOT / self.user / "ICON_records.csv"  # the "ICON" the bot writes to
        with out.open("a", encoding="utf-8") as f:
            for i, r in enumerate(good, start=1):
                if self.ctl["build"] == "defect" and i == 3:
                    raise BotError("System.NullReferenceException: Object reference not set to an instance of an object.",
                                   [f"at Genie.{self.ns}.Icon.RecordBuilder.SetIssuer(Bond bond) in RecordBuilder.cs:line 211",
                                    f"at Genie.{self.ns}.Icon.RecordBuilder.Build(Bond bond) in RecordBuilder.cs:line 96",
                                    f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 164"])
                f.write(f"{datetime.now().isoformat()},{self.task},{r['ISIN']}\n")
        self.step("Saving to ICON", 95)
        self.step(f"{len(good)} of {len(rows)} records set up", 100, wait=0.4)

    def read_input(self, path: Path) -> list[dict]:
        if not path.exists():
            raise BotError(f"System.IO.FileNotFoundException: Could not find file '{path}'.",
                           [f"at Genie.{self.ns}.InputReader.Open(String path) in InputReader.cs:line 38"])
        try:
            if sys.platform == "win32":  # Excel keeps the file open with no sharing – this fails like FileShare.None
                with path.open("r+b"):
                    pass
            with path.open(encoding="utf-8", newline="") as f:
                return list(csv.DictReader(f))
        except PermissionError as e:
            raise BotError(f"System.IO.IOException: The process cannot access the file '{path}' because it is being "
                           "used by another process.",
                           ["at System.IO.FileStream.ValidateFileHandle(SafeFileHandle fileHandle)",
                            f"at Genie.{self.ns}.InputReader.Open(String path) in InputReader.cs:line 42",
                            f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 118"]) from e

    def call_pricing(self) -> None:
        url = f"http://127.0.0.1:{common.API_PORT}/prices"
        where = [f"at Genie.{self.ns}.Pricing.PricingClient.GetPrices() in PricingClient.cs:line 52",
                 f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 131"]
        try:
            # the window is not repainted while the bot waits for the API – a slow API freezes it too
            with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310 – the local fake API
                r.read()
        except urllib.error.HTTPError as e:
            raise BotError(f"System.Net.WebException: The remote server returned an error: ({e.code}) "
                           f"{'Server Unavailable' if e.code == 503 else e.reason}. Pricing API did not answer.", where) from e
        except TimeoutError as e:
            raise BotError("System.TimeoutException: The Pricing API did not answer within 30 seconds.", where) from e
        except (urllib.error.URLError, ConnectionError, OSError) as e:
            if "timed out" in str(e):
                raise BotError("System.TimeoutException: The Pricing API did not answer within 30 seconds.", where) from e
            raise BotError("System.Net.WebException: Unable to connect to the remote server. Pricing API is not "
                           "responding.", where) from e

    def process(self, rows: list[dict]) -> None:
        """Real CPU work per row, on the UI thread. A big file keeps the bot busy – and its window frozen – for an hour
        without a new log line (a long run), unless progress lines are switched on."""
        per_row = self.ctl["ms_per_row"] / 1000 if len(rows) > 100 else 0.05
        every = 500 if self.ctl["progress_lines"] else 0
        for i, _ in enumerate(rows, start=1):
            end = time.perf_counter() + per_row
            x = 0
            while time.perf_counter() < end:  # busy, like parsing and validating a bond record
                x = (x * 31 + i) % 1000003
            if every and i % every == 0:
                self.line("INFO", f"Processed {i} / {len(rows)}")
            if len(rows) <= 100:
                self.bar["value"] = 35 + 50 * i / len(rows)
                self.root.update()

    def finish(self) -> None:
        if self.code == 0:
            self.line("INFO", "Bot Run Partially Completed" if self.warnings else "Bot Run Completed")
            self.code = 2 if self.warnings else 0
            self.status.config(text="Partially completed – some input rows were skipped." if self.warnings
                               else "Completed.", fg="#9a6700" if self.warnings else "#107c10")
        self.log.close()
        self.detail.config(text="Uploading the log…")
        self.pump(0.3)
        self.upload()
        self.pump(3)
        self.root.destroy()

    def upload(self) -> None:
        """Today's flow, unchanged: the bot uploads its own log at the end of the run (not when it hangs)."""
        url, key = os.environ.get("GENIE_PULSE_URL", ""), os.environ.get("GENIE_SIM_KEY", "")
        if not (url and key):
            self.detail.config(text="Log kept on this PC only (no Genie Pulse address).")
            return
        try:
            common.upload_bot_log(url, key, self.bot, self.task, self.user, self.started, self.log_path.read_bytes())
            self.detail.config(text="Log uploaded to BOT_LOG (simulator folder).")
        except common.PulseError as e:
            self.detail.config(text=f"Log not uploaded: {e}"[:120])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-dir", required=True)
    b = Bot(Path(ap.parse_args().task_dir))
    b.root.mainloop()
    return b.code


if __name__ == "__main__":
    sys.exit(main())
