"""The demo scenarios: realistic Genie Bot logs in the agreed log format (docs/GENIE_BOT_LOG_FORMAT.md).

Standard library only. All values are fake: employee numbers 9000000x, ISINs XS000000000x, machine PC-SIM-01.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

BOT = "IM"
VERSION = "4.2.1"
WRITE_STEPS = ("Creating ICON record", "Saving to ICON")  # same write-step lines as entered in Genie Pulse
COMPLETED = "Bot Run Completed"
PARTIAL = "Bot Run Partially Completed"


@dataclass
class Line:
    level: str  # INFO | WARNING | ERROR – "WARNING [DATA]" for data warnings
    text: str
    stack: list[str] = field(default_factory=list)


@dataclass
class Scenario:
    id: int
    key: str
    title: str
    shows: str  # what the demo audience sees in Genie Pulse
    task: str
    users: list[str]
    lines: list[Line]
    end: str  # "error" | "partial" | "clean" | "hang"
    failure_type: str = ""  # ERROR_EXIT | HANG (empty for a clean run)
    exit_code: int = 0
    action: str = "rerun-ok"  # default for --auto: rerun-ok | rerun-fail | ticket | close
    mode: str = "attended"
    tasks: dict[str, str] = field(default_factory=dict)  # per-user task (a known issue across two tasks)
    hint: str = ""  # where to look in the console afterwards

    def task_for(self, user: str) -> str:
        return self.tasks.get(user, self.task)

    @property
    def guard_uploads(self) -> bool:
        """GenieGuard uploads failures only; a clean run (even with [WARN] lines) stays on the PC."""
        return self.end in ("error", "partial", "hang")


def _steps(*texts: str) -> list[Line]:
    return [Line("INFO", t) for t in texts]


LOGIN = _steps("Reading input file Bond_Input.xlsx", "Input rows found: 12", "Logging in to ICON", "ICON login successful")
FILE_LOCKED = Line("ERROR", "System.IO.IOException: The process cannot access the file "
                            "'C:\\Genie\\Tasks\\DMDS\\Bond_Input.xlsx' because it is being used by another process.",
                   ["at System.IO.FileStream.ValidateFileHandle(SafeFileHandle fileHandle)",
                    "at Genie.IM.BondSetup.InputReader.Open(String path) in InputReader.cs:line 42",
                    "at Genie.IM.BondSetup.Runner.Run() in Runner.cs:line 118"])
NULL_REF = Line("ERROR", "System.NullReferenceException: Object reference not set to an instance of an object.",
                ["at Genie.IM.Icon.RecordBuilder.SetIssuer(Bond bond) in RecordBuilder.cs:line 211",
                 "at Genie.IM.Icon.RecordBuilder.Build(Bond bond) in RecordBuilder.cs:line 96",
                 "at Genie.IM.BondSetup.Runner.Run() in Runner.cs:line 164"])

SCENARIOS: list[Scenario] = [
    Scenario(1, "clean", "Clean run", "Nothing to do – GenieGuard uploads nothing", "DMDS Bond Set-up", ["90000001"],
             LOGIN + _steps("Creating ICON record for ISIN=XS0000000001", "Saving to ICON", "12 of 12 bonds set up",
                            COMPLETED), "clean", action="close",
             hint="Nothing appears in Genie Pulse: clean runs are not uploaded."),
    Scenario(2, "file-locked", "Excel input file left open",
             "Answered by a rule → the user closes Excel → rerun OK → incident resolved", "DMDS Bond Set-up",
             ["90000002"], _steps("Reading input file Bond_Input.xlsx") + [FILE_LOCKED], "error", "ERROR_EXIT", 1,
             hint="Incidents → the run shows 'Answered by rule FILE_LOCKED', then 'Rerun worked' and Resolved."),
    Scenario(3, "partial-data", "Bad input data, partly completed",
             "Partly completed: one item failed, input data warnings shown to the user and under Data warnings",
             "Fidessa GBM", ["90000003"],
             _steps("Reading Fidessa trade file GBM_Trades.csv", "Trade rows found: 9")
             + [Line("WARNING [DATA]", "ISIN XS0000000002 not found in security master – row 4 skipped"),
                Line("WARNING [DATA]", "Settlement date missing for trade row 7 – row skipped"),
                Line("INFO", "Booking trade for ISIN=XS0000000004"),
                Line("ERROR", "System.FormatException: Price 'N/A' for ISIN XS0000000003 is not a valid number.",
                     ["at Genie.IM.Fidessa.TradeParser.ParsePrice(String raw) in TradeParser.cs:line 57"]),
                Line("INFO", "6 of 9 trades booked"), Line("INFO", PARTIAL)],
             "partial", "ERROR_EXIT", 2, action="close",
             hint="Incidents → 'Partly completed'; Incidents → Data warnings lists the two input problems."),
    Scenario(4, "outage", "Pricing API down for several users",
             "Outage spotted → 'not a bot issue' → reruns held until the system is back", "DMDS Bond Set-up",
             ["90000011", "90000012", "90000013", "90000014"],
             LOGIN + [Line("INFO", "Fetching prices from https://pricing-api.corp.example/v1/prices for 12 bonds"),
                      Line("ERROR", "System.Net.WebException: The remote server returned an error: (503) Service "
                                    "Unavailable. Pricing API did not respond.",
                           ["at Genie.IM.Pricing.PriceClient.Fetch(String isin) in PriceClient.cs:line 33"])],
             "error", "ERROR_EXIT", 1, action="close",
             hint="Systems & outages → Pricing API is open; the users were told it is not a bot problem."),
    Scenario(5, "bot-defect", "Bot defect for 3 users in 2 tasks",
             "One known issue, one Jira ticket with a per-task breakdown → In Testing → reruns OK → team told to close",
             "DMDS Bond Set-up", ["90000005", "90000006", "90000007"],
             LOGIN + _steps("Creating ICON record for ISIN=XS0000000001") + [NULL_REF], "error", "ERROR_EXIT", 1,
             action="ticket", tasks={"90000007": "Warrants Recon"},
             hint="Incidents → Known issues: one issue with 3 runs, 3 users, 2 tasks. Confirm it and raise Jira."),
    Scenario(6, "regression", "Same defect after the ticket was Done",
             "Regression → Genie team alerted → reopen (comment only) or a new linked ticket", "DMDS Bond Set-up",
             ["90000008"], LOGIN + _steps("Creating ICON record for ISIN=XS0000000005") + [NULL_REF], "error",
             "ERROR_EXIT", 1, action="close",
             hint="Known issues → the issue shows 'Regression'; the team mailbox got one alert."),
    Scenario(7, "hang", "Bot hangs on a Fidessa screen",
             "GenieGuard stops it after 30 s of silence → reason HANG → answer for the user", "Fidessa GBM",
             ["90000009"], _steps("Opening Fidessa", "Opening the export screen", "Waiting for the export window"),
             "hang", "HANG", -1,
             hint="Incidents → failure type HANG, answered by rule HANG_NO_ERROR."),
    Scenario(8, "code-warning", "Code warning in a catch block, run completed",
             "No incident, no user message → a code finding for the developers", "Warrants Recon", ["90000010"],
             _steps("Opening Excel workbook Warrants.xlsx")
             + [Line("WARNING", "System.Runtime.InteropServices.COMException (0x80010001): Call was rejected by "
                                "callee. – retrying (1/3)")]
             + _steps("Excel workbook opened on retry", "412 warrants reconciled", COMPLETED), "clean", action="close",
             hint="Clean runs are not uploaded by GenieGuard, so this one goes to the simulator log folder: Log intake "
                  "→ Fetch logs → Simulator folder → Scan → Process, then Code findings."),
    Scenario(9, "unknown", "New error no rule knows",
             "No rule or past fix → AI diagnosis → L2 review", "Warrants Recon", ["90000015"],
             _steps("Loading warrants from source", "Loading warrants from target", "Reconciling warrants")
             + [Line("ERROR", "Genie.IM.Recon.ReconMismatchException: Warrant count differs between source (412) and "
                              "target (409) after reconciliation.",
                     ["at Genie.IM.Recon.Reconciler.Check(Int32 source, Int32 target) in Reconciler.cs:line 77"])],
             "error", "ERROR_EXIT", 1, action="ticket",
             hint="Incidents → answered by the AI (if the AI is on) → L2 Review → Needs review."),
    Scenario(10, "rerun-fails", "Rerun fails again",
             "The advice did not work → the incident comes back to L2 as 'Fix failed'", "DMDS Bond Set-up",
             ["90000016"], _steps("Reading input file Bond_Input.xlsx") + [FILE_LOCKED], "error", "ERROR_EXIT", 1,
             action="rerun-fail", hint="Incidents → state 'Fix failed'; My Work lists it for L2."),
    Scenario(11, "unattended", "Unattended overnight run fails",
             "No window → a ticket is requested automatically → user and team told", "DMDS Bond Set-up",
             ["90000017"], LOGIN + _steps("Reading coupon schedule for ISIN=XS0000000006") + [Line(
                 "ERROR", "System.IndexOutOfRangeException: Index was outside the bounds of the array.",
                 ["at Genie.IM.Icon.CouponSchedule.Read(Bond bond) in CouponSchedule.cs:line 58",
                  "at Genie.IM.BondSetup.Runner.Run() in Runner.cs:line 171"])], "error",
             "ERROR_EXIT", 1, action="close", mode="unattended",
             hint="Incidents → mode unattended, ticket requested by the system."),
]
BY_ID = {s.id: s for s in SCENARIOS}
BY_KEY = {s.key: s for s in SCENARIOS}


def find(ref: str | int) -> Scenario:
    s = BY_ID.get(int(ref)) if str(ref).isdigit() else BY_KEY.get(str(ref))
    if s is None:
        raise KeyError(f"no scenario '{ref}' – see 'sim list'")
    return s


def stamp(t: datetime) -> str:
    """The bots' Windows timestamp: 12/16/2026 10:12:09 AM."""
    h = t.hour % 12 or 12
    return f"{t.month}/{t.day}/{t.year} {h}:{t:%M:%S} {'AM' if t.hour < 12 else 'PM'}"


def header(task: str, user: str, mode: str, bot: str = BOT) -> list[Line]:
    return _steps(f"{bot} PROD Bot triggered", f"Version : Ver. {VERSION}", f"Task : {task}",
                  f"Logged in user : {user}", f"Run mode : {mode}")


def clean_lines(task: str) -> list[Line]:
    """A successful run of the same task (used for reruns)."""
    if task == "Fidessa GBM":
        return _steps("Opening Fidessa", "Opening the export screen", "9 of 9 trades booked", COMPLETED)
    if "Warrants" in task:
        return _steps("Reconciling warrants", "412 warrants reconciled", COMPLETED)
    return LOGIN + _steps("Creating ICON record for ISIN=XS0000000001", "Saving to ICON", "12 of 12 bonds set up",
                          COMPLETED)


def render(lines: list[Line], start: datetime) -> list[str]:
    """Log text, one second per event, stack lines without a timestamp."""
    out: list[str] = []
    for i, ln in enumerate(lines):
        lvl = "WARNING] [DATA" if ln.level == "WARNING [DATA]" else ln.level
        out.append(f"{stamp(start + timedelta(seconds=i))}\t[{lvl}] : {ln.text};")
        out += [f"   {x}" for x in ln.stack]
    return out


def last_step(lines: list[Line]) -> str:
    steps = [ln.text for ln in lines if ln.level == "INFO" and ln.text not in (COMPLETED, PARTIAL)]
    return steps[-1] if steps else ""


def write_step_reached(lines: list[Line]) -> bool:
    return any(ln.level == "INFO" and ln.text.startswith(WRITE_STEPS) for ln in lines)
