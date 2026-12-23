"""A fake Genie bot: its own process and window, doing its work on the UI thread like the real WinForms bots.

Started by GenieGuard (or by the wrapper when GenieGuard is off) with --task-dir. It reads task.json and the input file
in that folder, writes its log there line by line in the real format and – at the end of the run, as today – uploads
its log to the simulator's BOT_LOG folder in Genie Pulse.

What the run runs into is the scenario armed for this user and task in Test controls (common.SCENARIOS). The window
shows only what a real user would see – never the scenario's name.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import tkinter as tk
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
        sc = common.scenario_for(self.cfg["user"], self.cfg["bot"], self.cfg["task"])
        self.scenario, self.freeze_step = sc["scenario"], sc.get("step") or "icon"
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
        if self.scenario == "frozen" and text.startswith(common.FREEZE_STEPS.get(self.freeze_step, "\0")):
            self.freeze()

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
        if self.scenario == "icon_down":
            self.pump(8)
            raise BotError("Genie.IM.Icon.IconLoginException: ICON is not responding – the login page did not load "
                           "within 60 seconds.",
                           [f"at Genie.{self.ns}.Icon.IconSession.Login(String user) in IconSession.cs:line 74",
                            f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 102"])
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

        if self.scenario == "unknown" and len(good) >= 3:
            self.step("Checking bond workflow states", 33)
            raise BotError(f"Genie.{self.ns}.Workflow.WorkflowStateException: Unexpected state 'PENDING_APPROVAL' for "
                           f"bond {good[2]['ISIN']} – expected 'DRAFT'.",
                           [f"at Genie.{self.ns}.Workflow.StateGuard.Expect(Bond bond, String state) in StateGuard.cs:line 58",
                            f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 140"])
        self.step(f"Processing {len(good)} rows", 35, wait=0.6)
        self.process(good)
        self.step("Creating ICON records", 85)
        out = common.ROOT / self.user / "ICON_records.csv"  # the "ICON" the bot writes to
        with out.open("a", encoding="utf-8") as f:
            for i, r in enumerate(good, start=1):
                if self.scenario == "defect" and i == 3:
                    raise BotError("System.NullReferenceException: Object reference not set to an instance of an object.",
                                   [f"at Genie.{self.ns}.Icon.RecordBuilder.SetIssuer(Bond bond) in RecordBuilder.cs:line 211",
                                    f"at Genie.{self.ns}.Icon.RecordBuilder.Build(Bond bond) in RecordBuilder.cs:line 96",
                                    f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 164"])
                f.write(f"{datetime.now().isoformat()},{self.task},{r['ISIN']}\n")
        self.step("Saving to ICON", 95)
        self.step(f"{len(good)} of {len(rows)} records set up", 100, wait=0.4)

    def read_input(self, path: Path) -> list[dict]:
        want = {"bad_rows": "bad", "long_run": "large"}.get(self.scenario, "normal")
        if common.input_kind(path) != want or not path.exists():  # the presenter's scenario decides the input
            common.write_input(path, want)
        reader = [f"at Genie.{self.ns}.InputReader.Open(String path) in InputReader.cs:line 42",
                  f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 118"]
        if self.scenario == "file_missing":
            raise BotError(f"System.IO.FileNotFoundException: Could not find file '{path}'.",
                           [f"at Genie.{self.ns}.InputReader.Open(String path) in InputReader.cs:line 38"])
        if self.scenario == "file_in_use":  # simulated: the same exception Excel's lock causes, no Excel needed
            self.pump(1)
            raise BotError(f"System.IO.IOException: The process cannot access the file '{path}' because it is being "
                           "used by another process.", ["at System.IO.FileStream.ValidateFileHandle(SafeFileHandle fileHandle)",
                                                         *reader])
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def call_pricing(self) -> None:
        """The call fails inside the bot, exactly as the real HttpWebRequest would – no fake server, no port."""
        where = [f"at Genie.{self.ns}.Pricing.PricingClient.GetPrices() in PricingClient.cs:line 52",
                 f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 131"]
        if self.scenario == "api_503":
            time.sleep(2)  # a blocking call on the UI thread, like the real bot
            raise BotError("System.Net.WebException: The remote server returned an error: (503) Server Unavailable. "
                           "Pricing API did not answer.", ["at System.Net.HttpWebRequest.GetResponse()", *where])
        if self.scenario == "api_timeout":
            self.pump(30)  # waits for the answer that never comes
            raise BotError("System.TimeoutException: The Pricing API did not answer within 30 seconds.",
                           ["at System.Net.HttpWebRequest.GetResponse()", *where])
        if self.scenario == "api_refused":
            time.sleep(1)
            raise BotError("System.Net.WebException: Unable to connect to the remote server. Pricing API is not "
                           "responding.", ["at System.Net.HttpWebRequest.GetResponse()", *where])
        time.sleep(0.5)

    def process(self, rows: list[dict]) -> None:
        """Real CPU work per row. A big file keeps the bot busy for a long time without a new log line (a long run).
        The window keeps repainting and shows the row count, so only a frozen bot shows Not Responding – the audience
        can tell 'busy' from 'stuck' the way GenieGuard does."""
        per_row = float(os.environ.get("GENIE_SIM_MS_PER_ROW", "180")) / 1000 if len(rows) > 100 else 0.05
        every = 0  # no progress lines: the log stays silent, like today's bots
        last_paint = 0.0
        for i, _ in enumerate(rows, start=1):
            if len(rows) > 100 and time.perf_counter() - last_paint > 0.4:
                last_paint = time.perf_counter()
                self.bar["value"] = 35 + 50 * i / len(rows)
                self.detail.config(text=f"Processing record {i:,} of {len(rows):,} – a large file takes a while…")
                self.root.update()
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
        if not os.environ.get("GENIE_GUARD_RUN"):  # GenieGuard off: note the run for Test controls ourselves
            common.note_run({"run_id": self.log_path.name, "user": self.user, "bot": self.bot, "task": self.task,
                             "result": {0: "completed", 2: "partially completed"}.get(self.code, "failed"),
                             "guard": False})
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
