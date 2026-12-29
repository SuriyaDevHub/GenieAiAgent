"""A fake Genie bot: one window per bot, with its own task list – like the real WinForms bots.

The wrapper copies the bot's files to its folder and starts it (through GenieGuard, or directly when GenieGuard is off)
with --bot-dir. The window lists the user's tasks for this bot; the user picks one and presses Run task. Each task run
writes its OWN log file in <bot folder>\\<task>\\, line by line in the real format (bot and task name in the first
lines), and at its end uploads that log to the simulator's BOT_LOG folder, as today. Then the bot goes back to its task
list: the user can run another task, or close the bot. A user may open the same bot twice and run a different task in
each window.

What a run runs into is the scenario armed for this user and task in Test controls (common.SCENARIOS). The window shows
only what a real user would see – never the scenario's name.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import tkinter as tk
from datetime import date, datetime
from pathlib import Path
from tkinter import ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

BOT_DOWNLOAD = "Bot download"


class BotError(Exception):
    def __init__(self, text: str, stack: list[str]):
        super().__init__(text)
        self.text, self.stack = text, stack


class Bot:
    def __init__(self, folder: Path):
        self.folder = folder
        self.info = json.loads((folder / "bot.json").read_text("utf-8"))
        self.bot, self.user, self.mode = self.info["bot"], self.info["user"], self.info.get("mode", "attended")
        self.tasks = list(self.info.get("tasks", []))
        self.no_access = set(self.info.get("no_access_tasks") or [])
        self.bot_refused = self.info.get("bot_access") is False
        if self.bot_refused:  # the wrapper's bot download is refused: no task list – one short "download" run
            self.tasks = [BOT_DOWNLOAD]
        self.ns = "".join(ch for ch in self.bot if ch.isalnum()) or "Bot"
        self.running = False
        self.done = 0
        self.log = None

        self.root = tk.Tk()
        self.root.title(f"{self.bot} Bot")
        self.root.geometry("600x600")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        tk.Label(self.root, text=f"{self.bot} Bot", font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=16, pady=(14, 0))
        tk.Label(self.root, text=f"User: {self.user}   ·   Version {self.info.get('version', '4.2.1')}   ·   {self.mode}",
                 fg="#555").pack(anchor="w", padx=16)
        top = tk.Frame(self.root)
        top.pack(fill="x", padx=16, pady=(12, 0))
        tk.Label(top, text="Tasks", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.list = tk.Listbox(top, height=min(6, max(3, len(self.tasks))), exportselection=False, width=50)
        for t in self.tasks:
            self.list.insert("end", t)
        if self.tasks:
            self.list.selection_set(0)
        self.list.pack(anchor="w", fill="x")
        self.list.bind("<Double-Button-1>", lambda _e: self.run_task())
        row = tk.Frame(top)
        row.pack(fill="x", pady=6)
        self.run_btn = ttk.Button(row, text="Run task", command=self.run_task)
        self.run_btn.pack(side="left")
        self.close_btn = ttk.Button(row, text="Close", command=self.close)
        self.close_btn.pack(side="left", padx=8)
        self.status = tk.Label(self.root, text="Pick a task and press Run task." if self.tasks else
                               "No tasks are allocated to you for this bot.", font=("Segoe UI", 11), anchor="w")
        self.status.pack(fill="x", padx=16, pady=(10, 6))
        self.bar = ttk.Progressbar(self.root, mode="determinate", maximum=100)
        self.bar.pack(fill="x", padx=16)
        self.detail = tk.Label(self.root, text="", fg="#555", anchor="w")
        self.detail.pack(fill="x", padx=16, pady=6)
        self.ask = tk.Frame(self.root)  # the task's own input form, when it has one
        self.ask.pack(fill="both", expand=True, padx=16)
        # automated checks only: tasks to run one after another without clicks (from the env, or written by the test
        # into bot.json just before this window opens)
        self.auto = [t for t in (os.environ.get("GENIE_SIM_AUTO_TASKS") or self.info.get("test_auto_tasks", "")).split(";") if t]
        if self.bot_refused:
            self.status.config(text=f"Downloading the {self.bot} bot…")
            self.root.after(800, self.run_task)
        elif self.auto:
            self.root.after(1500, self.next_auto)

    def next_auto(self) -> None:
        if not self.auto:
            if os.environ.get("GENIE_SIM_AUTO_CLOSE"):
                self.root.after(1500, self.close)
            return
        task = self.auto.pop(0)
        if task in self.tasks:
            self.list.selection_clear(0, "end")
            self.list.selection_set(self.tasks.index(task))
        self.run_task()

    def close(self) -> None:
        if self.running:  # like the real bots: it can't be closed while a task runs
            return
        self.root.destroy()

    def run_task(self) -> None:
        if self.running or not self.tasks:
            return
        sel = self.list.curselection()
        self.task = self.tasks[sel[0] if sel else 0]
        self.running = True
        self.list.config(state="disabled")
        self.run_btn.config(state="disabled")
        self.close_btn.config(state="disabled")
        self.status.config(fg="#1b1b1b")
        self.bar["value"] = 0
        self.detail.config(text="")
        self.task_folder = common.task_dir(self.user, self.bot, self.task)
        self.task_folder.mkdir(parents=True, exist_ok=True)
        if not (self.task_folder / "Input.csv").exists():
            common.write_input(self.task_folder / "Input.csv", "normal")
        self.cfg = {"bot": self.bot, "task": self.task, "user": self.user, "mode": self.mode,
                    "version": self.info.get("version", "4.2.1"), "input": "Input.csv"}
        sc = common.scenario_for(self.user, self.bot, self.task)
        self.scenario, self.freeze_step = sc["scenario"], sc.get("step") or "icon"
        self.started = datetime.now()
        self.log_path = self.task_folder / common.log_name(self.user, self.started)
        self.log = self.log_path.open("w", encoding="utf-8")  # kept open for the whole run, like a .NET StreamWriter
        self.warnings = 0
        self.code = 0
        self.profile = common.task_profile(self.bot, self.task)
        self.chosen: dict[str, str] = {}
        self.root.after(200, self.run)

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

    # ── what the user selects before the run (dummy data only) ────────────────────────────────────
    def ask_user(self) -> bool:
        """Shows the task's form or file list and waits for the user – the window stays responsive while it waits
        (that is how GenieGuard tells 'waiting for the user' from 'frozen'). False = the user cancelled."""
        p = self.profile
        if p["type"] == "batch":
            return True
        unattended = self.mode == "unattended"
        if unattended:  # nobody to ask: the task's defaults
            self.chosen = self.defaults()
            self.line("INFO", "Unattended run – default selections used")
            return True
        what = "file selection" if p["type"] == "file" else "selection form"
        self.status.config(text="Please make your selections and press Run." if p["type"] == "form"
                           else "Please pick the input file and press Run.")
        if common.log_waiting_line():
            self.line("INFO", f"Waiting for user input: {self.task} {what}")
        answer = tk.StringVar(value="")
        widgets: dict[str, tk.Variable] = {}
        grid = tk.Frame(self.ask)
        grid.pack(fill="x", pady=(4, 8))
        if p["type"] == "form":
            for n, f in enumerate(p["fields"]):
                tk.Label(grid, text=f["name"], anchor="w", width=16).grid(row=n, column=0, sticky="w", pady=3)
                v = tk.StringVar(value=self.default_for(f))
                if f["kind"] == "choice":
                    w = ttk.Combobox(grid, textvariable=v, values=f["choices"], state="readonly", width=32)
                else:
                    w = ttk.Entry(grid, textvariable=v, width=35)
                w.grid(row=n, column=1, sticky="w", pady=3)
                widgets[f["name"]] = v
        else:
            tk.Label(grid, text="Input file", anchor="w").pack(anchor="w")
            lb = tk.Listbox(grid, height=min(6, max(3, len(p["files"]))), exportselection=False, width=44)
            for name in p["files"]:
                lb.insert("end", name)
            lb.selection_set(0)
            lb.pack(anchor="w", pady=4)
            v = tk.StringVar(value=p["files"][0] if p["files"] else "")
            lb.bind("<<ListboxSelect>>", lambda _e: v.set(lb.get(lb.curselection()[0]) if lb.curselection() else ""))
            widgets["Input file"] = v
        msg = tk.Label(self.ask, text="", fg="#b00020", anchor="w")
        msg.pack(fill="x")
        row = tk.Frame(self.ask)
        row.pack(fill="x", pady=8)

        def ok() -> None:
            empty = [k for k, v in widgets.items() if not str(v.get()).strip()]
            if empty:
                msg.config(text=f"Please fill in: {', '.join(empty)}")
                return
            answer.set("run")

        ttk.Button(row, text="Run", command=ok).pack(side="left")
        ttk.Button(row, text="Cancel", command=lambda: answer.set("cancel")).pack(side="left", padx=8)
        auto = os.environ.get("GENIE_SIM_AUTO_FORM", "")  # automated checks only: "<seconds>:run|cancel"
        if auto:
            secs, _, what = auto.partition(":")
            self.root.after(int(float(secs) * 1000), lambda: ok() if what == "run" else answer.set("cancel"))
        self.root.wait_variable(answer)  # the event loop keeps running: responsive, idle, no new log line
        self.chosen = {k: str(v.get()).strip() for k, v in widgets.items()}
        for w in self.ask.winfo_children():
            w.destroy()
        if answer.get() != "run":
            return False
        return True

    def default_for(self, f: dict) -> str:
        if f["kind"] == "date":
            return f.get("default") or date.today().strftime("%d/%m/%Y")
        if f["kind"] == "choice":
            return f.get("default") or (f["choices"][0] if f["choices"] else "")
        return f.get("default", "")

    def defaults(self) -> dict:
        p = self.profile
        if p["type"] == "file":
            return {"Input file": p["files"][0] if p["files"] else self.cfg["input"]}
        return {f["name"]: self.default_for(f) for f in p["fields"]}

    def selection_text(self) -> str:
        return ", ".join(f"{k}={v}" for k, v in self.chosen.items()) or "today's run"

    # ── the task ──────────────────────────────────────────────────────────────────────────────────
    def run(self) -> None:
        c = self.cfg
        for t in (f"{self.bot} PROD Bot triggered", f"Version : Ver. {c.get('version', '4.2.1')}", f"Task : {self.task}",
                  f"Logged in user : {self.user}", f"Run mode : {c.get('mode', 'attended')}"):
            self.line("INFO", t)
        try:
            self.check_access()
            if not self.ask_user():
                self.line("INFO", "User cancelled the task")
                self.line("INFO", "Bot Run Cancelled")
                self.status.config(text="Cancelled – nothing was changed.", fg="#555")
                self.code = 3
                self.finish()
                return
            self.work()
        except BotError as e:
            self.line("ERROR", e.text, e.stack)
            self.status.config(text="The task stopped with an error.", fg="#b00020")
            self.code = 1
        except Exception as e:  # noqa: BLE001 – a bug in the simulator itself still ends like a bot crash
            self.line("ERROR", f"System.Exception: {type(e).__name__}: {e}", [f"at Genie.{self.ns}.Runner.Run()"])
            self.code = 1
        self.finish()

    def check_access(self) -> None:
        """The wrapper downloads the bot, then the bot downloads the task's files – both are refused without access."""
        if self.bot_refused:
            self.step(f"Downloading bot {self.bot} from the Genie server", 20, wait=0.8)
            raise BotError(f"Genie.Wrapper.BotAccessException: Bot download refused – user is not entitled to bot "
                           f"'{self.bot}' (403 Forbidden).",
                           ["at Genie.Wrapper.Downloader.GetBot(String bot) in Downloader.cs:line 58",
                            "at Genie.Wrapper.Program.Main(String[] args) in Program.cs:line 31"])
        self.step(f"Downloading task files for {self.task}", 5, wait=0.6)
        if self.task in self.no_access:
            raise BotError(f"Genie.Wrapper.TaskAccessException: Task download refused – user is not entitled to "
                           f"'{self.task}' (403 Forbidden).",
                           [f"at Genie.{self.ns}.TaskLoader.Download(String task) in TaskLoader.cs:line 41",
                            f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 88"])

    def work(self) -> None:
        c = self.cfg
        for k, v in self.chosen.items():
            self.line("INFO", f"Selected {k} : {v}")
        if self.chosen:
            self.step("Reading the selections", 3, wait=0.6)
        self.step("Logging in to ICON", 5)
        if self.scenario == "icon_down":
            self.pump(8)
            raise BotError("Genie.IM.Icon.IconLoginException: ICON is not responding – the login page did not load "
                           "within 60 seconds.",
                           [f"at Genie.{self.ns}.Icon.IconSession.Login(String user) in IconSession.cs:line 74",
                            f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 102"])
        self.step("ICON login successful", 10)

        name = self.chosen.get("Input file") or c["input"]
        inp = self.task_folder / common.safe(name)
        if self.profile["type"] == "form":
            self.step(f"Fetching records for {self.selection_text()}", 15)
        else:
            self.step(f"Opening input file {name}", 15)
        if self.scenario == "wrong_selection":
            self.pump(1)
            raise BotError(f"Genie.{self.ns}.Data.NoRecordsException: No records found for {self.selection_text()}. "
                           "Check the selection and run the task again.",
                           [f"at Genie.{self.ns}.Data.RecordSource.Load(Selection selection) in RecordSource.cs:line 64",
                            f"at Genie.{self.ns}.Runner.Run() in Runner.cs:line 112"])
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
        n = self.profile.get("rows", 12)
        if common.input_kind(path) != f"{want}:{20000 if want == 'large' else n}" or not path.exists():
            common.write_input(path, want, n)  # the presenter's scenario (and the task's row count) decide the input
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
        if self.code == 3:
            pass  # cancelled by the user: its own last line is already in the log
        elif self.code == 0:
            self.line("INFO", "Bot Run Partially Completed" if self.warnings else "Bot Run Completed")
            self.code = 2 if self.warnings else 0
            self.status.config(text="Partially completed – some input rows were skipped." if self.warnings
                               else "Completed.", fg="#9a6700" if self.warnings else "#107c10")
        self.log.close()
        self.detail.config(text="Uploading the log…")
        self.pump(0.3)
        self.upload()
        if not os.environ.get("GENIE_GUARD_ON"):  # GenieGuard off: note the run for Test controls ourselves
            common.note_run({"run_id": self.log_path.name, "user": self.user, "bot": self.bot, "task": self.task,
                             "result": {0: "completed", 2: "partially completed", 3: "cancelled"}.get(self.code, "failed"),
                             "guard": False})
        # back to the task list – the bot stays open for the next task
        self.running = False
        self.done += 1
        self.list.config(state="normal")
        self.run_btn.config(state="normal")
        self.close_btn.config(state="normal")
        if self.bot_refused:  # no bot to show: the download failed – the wrapper window is where the user goes back to
            self.status.config(text="The bot could not be downloaded – you do not have access to it.", fg="#b00020")
            self.run_btn.config(state="disabled")
            self.root.after(4000, self.root.destroy)
            return
        self.root.after(1500, self.next_auto)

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
    ap.add_argument("--bot-dir", required=True)
    b = Bot(Path(ap.parse_args().bot_dir))
    b.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
