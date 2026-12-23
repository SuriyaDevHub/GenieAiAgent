// GenieGuard – reference implementation in Node.js.
//
// GenieGuard is a small program that starts each Genie Bot task, watches it FROM OUTSIDE (the process and its log
// file), and on a failure hands the log to Genie Pulse through the S3 mailbox, then shows the user Genie Pulse's answer.
// The bot itself is not changed. Each function is labelled with the requirement it implements
// (docs/GENIEGUARD_REQUIREMENTS.md) and the C# call that does the same (docs/GENIEGUARD_FLOW.md).
//
// The S3 mailbox (all JSON is UTF-8):
//   status/dependencies.json                 Genie Pulse → GenieGuard   systems down, pilot mode   (read before a start)
//   incidents/users/<emp>/open.json          Genie Pulse → GenieGuard   this user's open failures  (read before a start)
//   incidents/incoming/<run_id>/log.txt      GenieGuard → Genie Pulse   the log, uploaded FIRST
//   incidents/incoming/<run_id>/meta.json    GenieGuard → Genie Pulse   run details; its arrival = "upload complete"
//   incidents/status/<run_id>.json           Genie Pulse → GenieGuard   the answer for the user (may change later)
//   incidents/submitted/<run_id>.json        GenieGuard → Genie Pulse   user clicked Raise ticket / Add me
//   incidents/outcome/<run_id>.json          GenieGuard → Genie Pulse   result of the rerun of a failed run
//   incidents/watch/<run_id>.json            GenieGuard → Genie Pulse   every run: start, every few min, end (Run monitor)
import { EventEmitter } from "node:events";
import { execFile, execFileSync, spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, readFileSync, statSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** FR-2: a unique run ID for every start – a GUID without dashes (32 hex characters). */
export function newRunId() {
  return randomUUID().replaceAll("-", "");
}

/** The PC's offset from UTC, e.g. "+05:30" (FR-24). */
export function utcOffset(d = new Date()) {
  const m = -d.getTimezoneOffset();
  const p = (n) => String(Math.floor(Math.abs(n))).padStart(2, "0");
  return `${m >= 0 ? "+" : "-"}${p(m / 60)}:${p(m % 60)}`;
}
const iso = (d) => {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}${utcOffset(d)}`;
};

/** The bot's own log name, as the C# bots write it: <emp>_Log_16Dec2026 10.12.03_AM.txt */
export function logName(user, d = new Date()) {
  const p = (n) => String(n).padStart(2, "0");
  const h = d.getHours() % 12 || 12;
  return `${user}_Log_${p(d.getDate())}${MONTHS[d.getMonth()].slice(0, 3)}${d.getFullYear()} ${p(h)}.${p(d.getMinutes())}.${p(d.getSeconds())}_${d.getHours() < 12 ? "AM" : "PM"}.txt`;
}

/** What the log says about the run: error lines, the last step reached, completion marker. */
export function readLog(text) {
  const lines = text.split(/\r?\n/).filter(Boolean);
  const errors = lines.filter((l) => /\t\[(ERROR|FATAL)\]/i.test(l));
  const steps = lines.filter((l) => /\t\[INFO\] : /.test(l)).map((l) => l.split("[INFO] : ")[1].replace(/;$/, ""));
  const completed = lines.some((l) => /Bot Run (Partially )?Completed/i.test(l));
  return { lines, errors, lastStep: steps.at(-1) ?? "", completed,
    writeStepReached: steps.some((s) => /Creating ICON record|Saving to ICON/i.test(s)) };
}

/**
 * Decide whether the run failed and how (meta.json failure_type):
 *   HANG – alive but silent too long · CRASH – ended with no error line and no completion line ·
 *   ERROR_EXIT – non-zero exit code or an [ERROR] line · null – clean run
 */
export function classify({ exitCode, hung, log }) {
  if (hung) return "HANG";
  if (exitCode !== 0 && !log.errors.length && !log.completed) return "CRASH";
  // FR-4: finished ("Bot Run Partially Completed") with only [WARNING] [DATA] lines – not a failure. The bot's own
  // BOT_LOG upload carries the data warnings to Genie Pulse (console only, for L2).
  if (!log.errors.length && log.completed) return null;
  if (exitCode !== 0 || log.errors.length) return "ERROR_EXIT";
  return null;
}

// ── FR-4 / FR-25: is a silent bot busy or stuck? CPU time of the bot AND the programs it started (Excel, ICON client)
let TICK = 100;
try { if (process.platform === "linux") TICK = Number(execFileSync("getconf", ["CLK_TCK"]).toString().trim()) || 100; } catch { /* default */ }
const PS = "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,KernelModeTime,UserModeTime | ConvertTo-Csv -NoTypeInformation";

/** {ms, names} – CPU milliseconds used so far by pid and all its descendants; null when the OS can't tell us. */
export async function treeCpu(pid) {
  try {
    let procs; // [{pid, ppid, name, ms}]
    if (process.platform === "linux") {
      const { readdirSync } = await import("node:fs");
      procs = [];
      for (const d of readdirSync("/proc")) {
        if (!/^\d+$/.test(d)) continue;
        try {
          const st = readFileSync(`/proc/${d}/stat`, "utf8");
          const name = st.slice(st.indexOf("(") + 1, st.lastIndexOf(")"));
          const f = st.slice(st.lastIndexOf(")") + 2).split(" "); // f[1] = ppid, f[11] = utime, f[12] = stime
          procs.push({ pid: Number(d), ppid: Number(f[1]), name, ms: ((Number(f[11]) + Number(f[12])) * 1000) / TICK });
        } catch { /* process ended */ }
      }
    } else if (process.platform === "win32") { // C#: Process.TotalProcessorTime + Win32_Process.ParentProcessId
      const out = await new Promise((res, rej) => execFile("powershell.exe", ["-NoProfile", "-Command", PS], { timeout: 8000, windowsHide: true },
        (e, o) => (e ? rej(e) : res(o))));
      procs = out.split(/\r?\n/).slice(1).filter(Boolean).map((l) => {
        const [id, pp, name, k, u] = l.split('","').map((x) => x.replaceAll('"', ""));
        return { pid: Number(id), ppid: Number(pp), name, ms: (Number(k) + Number(u)) / 10000 };
      });
    } else return null;
    const ids = new Set([pid]);
    for (let grew = true; grew;) { grew = false; for (const p of procs) if (ids.has(p.ppid) && !ids.has(p.pid)) { ids.add(p.pid); grew = true; } }
    const mine = procs.filter((p) => ids.has(p.pid));
    if (!mine.length) return null;
    return { ms: mine.reduce((a, p) => a + p.ms, 0), names: [...new Set(mine.map((p) => p.name))] };
  } catch { return null; }
}

export class GenieGuard extends EventEmitter {
  /**
   * @param {object} o
   * @param {import('./store.js').LocalStore} o.store   the S3 mailbox
   * @param {string} o.user        the Windows login = employee number (from the wrapper / Environment.UserName)
   * @param {string} o.workDir     where the bots' task folders live (C:\GenieBot\Tasks on a real PC)
   * @param {number} o.hangSeconds silent log AND no CPU activity for this long = HANG (real: 30 min) – a busy bot is never stopped
   * @param {number} o.startupSeconds the same, before the bot's first log line (it may still be loading)
   * @param {number} o.longRunSeconds silent this long while busy = long run: report it, don't stop it (real: 15 min)
   * @param {number} o.reportSeconds how often a long run is reported to Genie Pulse (real: 5 min)
   * Genie Pulse publishes the real values per bot task in status/dependencies.json ("long_run"); the demo uses seconds.
   */
  constructor({ store, user, machine = os.hostname(), workDir, hangSeconds = 8, startupSeconds = 30, stepMs = 500, pollMs = 3000,
    answerTimeoutMs = 180000, simulated = true, longRunSeconds = 5, reportSeconds = 4, sampleMs = 1000 }) {
    super();
    Object.assign(this, { store, user, machine, workDir, hangSeconds, startupSeconds, stepMs, pollMs, answerTimeoutMs, simulated,
      longRunSeconds, reportSeconds, sampleMs });
    this.runs = new Map(); // run_id → { run, answer, watching }
    this.seq = 0;
  }

  /** Every step is reported as an event, so the flow page can draw it. lane: bot | guard | s3 | pulse | user */
  ev(lane, title, extra = {}) {
    const e = { id: ++this.seq, at: new Date().toISOString(), lane, title, ...extra };
    this.emit("event", e);
    return e;
  }

  async putJson(key, doc, run_id, why) {
    const body = JSON.stringify(doc, null, 2);
    await this.store.put(key, Buffer.from(body, "utf8"));
    this.ev("s3", key.split("/").slice(-2).join("/").replace(/[0-9a-f]{32}/, (m) => `${m.slice(0, 8)}…`), { kind: "file", run_id, file: { key, body }, text: why, dir: "up" });
  }

  async getJson(key) {
    const b = await this.store.get(key);
    if (!b) return null;
    try { return JSON.parse(b.toString("utf8")); } catch { return null; }
  }

  /** FR-14 + FR-23: before a task starts – systems that are down, and this user's open failure of this task. */
  async preflight(bot, task) {
    const deps = await this.getJson("status/dependencies.json");
    const down = (deps?.dependencies ?? []).filter((d) => d.status && d.status !== "OK"
      && (!d.used_by_bots?.length || d.used_by_bots.includes(bot)));
    const open = await this.getJson(`incidents/users/${this.user}/open.json`);
    const mine = (open?.tasks ?? []).find((t) => t.bot === bot && t.task === task) ?? null;
    this.ev("guard", "Pre-flight check", {
      kind: "preflight", text: [
        deps ? `status/dependencies.json read – ${down.length ? down.map((d) => `${d.name}: ${d.status}`).join(", ") : "all systems OK"}` : "status/dependencies.json not there yet – nothing known to be down",
        open ? `incidents/users/${this.user}/open.json read – ${mine ? `open failure for this task (${mine.phase})` : "nothing open for this task"}` : `no open.json for ${this.user} – nothing open`,
      ].join("\n"),
      file: deps ? { key: "status/dependencies.json", body: JSON.stringify(deps, null, 2) } : undefined,
    });
    if (down.length) this.ev("user", `Notice: ${down[0].name} is down`, { kind: "notice", text: down[0].message || "A system this task uses is down. You can wait or run anyway." });
    if (mine) this.ev("user", "You have an open problem with this task", { kind: "notice", text: `${mine.message || mine.title}\nThis run counts as the rerun of ${mine.run_id.slice(0, 8)}… (never blocked).` });
    return { down, open: mine };
  }

  /**
   * Run one task the way the wrapper would: GenieGuard starts the bot and watches it.
   * guard=false shows TODAY's behaviour: the bot runs alone and nobody watches it.
   */
  async runTask({ bot = "IM", task = "DMDS Bond Set-up", scenario = "clean", mode = "attended", parentRunId = null, guard = true, trigger = "user" }) {
    const run_id = newRunId();
    const started = new Date();
    const logFile = path.join(this.workDir, bot, task, logName(this.user, started));
    const run = { run_id, bot, task, scenario, mode, guard, trigger, parent_run_id: parentRunId, started, logFile };
    this.runs.set(run_id, { run });

    if (guard) {
      this.ev("guard", `Run ID ${run_id.slice(0, 8)}…`, { kind: "runid", run_id,
        text: `New run ID for this start (FR-2): ${run_id}\nA GUID without dashes. Every file about this run is named after it.${parentRunId ? `\nparent_run_id = ${parentRunId} – this run repeats that failed run.` : ""}` });
      const pf = await this.preflight(bot, task);
      if (!run.parent_run_id && pf.open?.run_id) run.parent_run_id = pf.open.run_id; // FR-23: next run of the task = its rerun
    } else {
      this.ev("guard", "No GenieGuard – the wrapper starts the bot directly", { kind: "absent", text: "No run ID, no pre-flight check, nobody watching the process." });
    }

    // Start the bot exactly as the wrapper's batch file does – GenieGuard only adds the watching.
    const child = spawn(process.execPath, [path.join(HERE, "bot.js"), "--scenario", scenario, "--bot", bot, "--task", task,
      "--user", this.user, "--log", logFile, "--step-ms", String(this.stepMs)], { stdio: "ignore" });
    run.pid = child.pid;
    this.ev("bot", `${bot} · ${task} started`, { kind: "start", run_id, text: `Process ${child.pid}\nLog: ${path.basename(logFile)}` });

    if (guard) await this.report(run, { phase: "started", silent: 0 }); // FR-26: every run is on the Run monitor
    const result = await this.watch(child, run);
    return guard ? this.afterRun(run, result) : this.today(run, result);
  }

  /** FR-3..FR-5, FR-25: watch the process and the log from outside. A frozen bot cannot report itself – GenieGuard can.
   *  Silent log + no CPU activity = hung (stopped). Silent log + busy CPU = long run (reported, never stopped). */
  watch(child, run) {
    return new Promise((resolve) => {
      let size = 0, lastGrow = Date.now(), done = false, sent = 0;
      let cpu = null, lastBusy = Date.now(), cpuKnown = false, sampling = false, names = [], cpuRecent = 0;
      let long = null; // { since, lastReport, busy } once the run counts as a long run
      const finish = (exitCode, hung) => {
        if (done) return;
        done = true;
        clearInterval(t);
        const text = existsSync(run.logFile) ? readFileSync(run.logFile, "utf8") : "";
        resolve({ exitCode, hung, text, log: readLog(text), ended: new Date(), long });
      };
      const sample = async () => { // CPU of the bot and its child processes, every sampleMs
        if (sampling || done) return;
        sampling = true;
        const now = await treeCpu(child.pid);
        if (now) {
          cpuKnown = true;
          names = now.names;
          if (cpu) {
            const delta = now.ms - cpu.ms;
            cpuRecent += delta;
            if (delta >= 0.05 * (Date.now() - cpu.at)) lastBusy = Date.now(); // ≥ 5 % of one core = busy
          }
          cpu = { ms: now.ms, at: Date.now() };
        }
        sampling = false;
      };
      let lastSample = 0;
      const t = setInterval(() => {
        if (Date.now() - lastSample >= this.sampleMs) { lastSample = Date.now(); sample(); }
        if (existsSync(run.logFile)) {
          const s = statSync(run.logFile).size;
          if (s > size) {
            size = s; lastGrow = Date.now();
            const lines = readFileSync(run.logFile, "utf8").split(/\r?\n/).filter(Boolean);
            for (; sent < lines.length; sent++) {
              const l = lines[sent];
              const level = (l.match(/\t\[(\w+)\]/) || [, l.trim().startsWith("at ") ? "STACK" : "INFO"])[1];
              this.ev("bot", l.split("\t")[1] ?? l.trim(), { kind: "log", level, run_id: run.run_id });
            }
            if (long) this.ev("bot", "Log moving again", { kind: "note", run_id: run.run_id, text: "The bot wrote a new line – still a long run, reports continue." });
          }
        }
        const now = Date.now();
        const silent = (now - lastGrow) / 1000;
        const busy = cpuKnown && now - lastBusy < 2 * this.sampleMs + 500;
        // ── long run: silent but busy – report, never stop
        if (!long && size && cpuKnown && busy && silent >= this.longRunSeconds) {
          long = { since: now, lastReport: 0, busy: true, reports: 0 };
          this.ev(run.guard ? "guard" : "bot", run.guard ? `Silent ${this.longRunSeconds}s but busy – long run, not hung` : "Window says Not Responding",
            { kind: "longrun", run_id: run.run_id, text: run.guard
              ? `No new log line, but the bot${names.length > 1 ? " and " + names.slice(1).join(", ") : ""} keep(s) using the CPU – it is working through a large input.\nGenieGuard does NOT stop it. It reports to Genie Pulse every ${this.reportSeconds}s (real: 5 min) so L2 can see it.`
              : "The bot is busy (its UI thread does the work), so Windows shows it as Not Responding. Nobody can tell busy from stuck." });
          if (!run.guard) this.ev("user", "Is it stuck?", { kind: "note", run_id: run.run_id, text: "After a long wait the user may kill it in Task Manager and phone support. Support has no way to see what the bot was doing." });
        }
        if (!long && run.guard && now - (run.lastReport ?? run.started) >= this.reportSeconds * 1000) {
          run.lastReport = now; // FR-26: a normal run reports every few minutes too
          this.report(run, { phase: "running", silent, busy, names, cpu: cpuRecent, lines: sent });
          cpuRecent = 0;
        }
        if (long && run.guard && now - long.lastReport >= this.reportSeconds * 1000) {
          long.lastReport = now;
          if (long.busy !== busy) {
            long.busy = busy;
            this.ev("guard", busy ? "Busy again" : "Gone quiet – no CPU activity", { kind: "note", run_id: run.run_id, text: busy ? "" :
              `Silent and idle. If it stays like this for ${this.hangSeconds}s (real: 30 min), GenieGuard treats it as hung. The team gets one "possibly stuck" e-mail.` });
          }
          long.names = names;
          this.report(run, { phase: busy ? "long_run" : "quiet", silent, busy, names, cpu: cpuRecent, lines: sent, long });
          cpuRecent = 0;
        }
        // ── hung: silent AND idle (or no CPU information) for the hang time
        const quietFor = (now - Math.max(lastGrow, cpuKnown ? lastBusy : 0)) / 1000;
        const limit = size ? this.hangSeconds : Math.max(this.hangSeconds, this.startupSeconds);
        if (silent >= limit && quietFor >= limit && !(run.guard === false && busy)) {
          if (run.guard) {
            this.ev("guard", `No log line and no activity for ${this.hangSeconds}s – bot is hung`, { kind: "hang", run_id: run.run_id,
              text: "The bot window is frozen (its UI thread is blocked) and it uses no CPU – it will never finish.\nGenieGuard is a separate process, so it still works: it stops the bot and uploads the log written so far." });
            child.kill();
          } else {
            this.ev("bot", "Window frozen – the bot never ends", { kind: "frozen", run_id: run.run_id, level: "HANG",
              text: "Nothing is uploaded: a frozen bot never reaches its end-of-run upload." });
            child.kill();
          }
          finish(null, true);
        }
      }, 250);
      child.on("exit", (code) => setTimeout(() => finish(code ?? 0, false), 300)); // let the last write land
    });
  }

  /** FR-26: incidents/watch/<run_id>.json – every run, rewritten at its start, every few minutes and at its end.
   *  Genie Pulse keeps one record per run (Run monitor); a long run is one that passed its task's long-run limit. */
  async report(run, { phase, silent, busy = true, names = [], cpu = 0, lines = 0, long }) {
    if (!run.guard) return;
    run.reports = (run.reports ?? 0) + 1;
    if (long) long.reports += 1;
    const text = existsSync(run.logFile) ? readFileSync(run.logFile, "utf8") : "";
    const log = readLog(text);
    const progress = [...log.lines].reverse().map((l) => l.match(/Processed\s+([\d,]+\s*\/\s*[\d,]+)/i)).find(Boolean)?.[1] ?? "";
    const doc = {
      schema: 1, run_id: run.run_id, bot: run.bot, task: run.task, bot_version: "4.2.1", user_id: this.user, machine: this.machine,
      mode: run.mode, started_at: iso(run.started), utc_offset: utcOffset(run.started), updated_at: iso(new Date()),
      phase,                // started | running | long_run | quiet | completed | partial | failed | hung
      parent_run_id: run.parent_run_id ?? "",
      minutes_running: +((Date.now() - run.started) / 60000).toFixed(1),
      silent_minutes: +(silent / 60).toFixed(1),
      busy, cpu_seconds_recent: +(cpu / 1000).toFixed(1), // CPU of the bot + Excel / ICON client since the last report
      lines: lines || log.lines.length, last_step: log.lastStep, progress, // "Processed 500 / 20000" if the bot logs it
      processes: names.length ? names : long?.names?.length ? long.names : ["bot"],
      ...(this.simulated ? { simulated: true } : {}),
    };
    const why = phase === "started" ? "Start report: the run appears on the Run monitor (L2 only) – bot, task, user, started."
      : ["completed", "partial", "failed", "hung"].includes(phase) ? `End report (${phase}): the Run monitor records the result and how long it took.`
        : long && long.reports === 1 ? "First long-run report: Genie Pulse marks the run as a long run – L2 only. Not an error: no answer, no e-mail to the user, no ticket."
          : `Report ${run.reports}: the same file is rewritten; Genie Pulse adds a point to the run's timeline.`;
    await this.putJson(`incidents/watch/${run.run_id}.json`, doc, run.run_id, why);
    if (long && long.reports === 1 && phase !== "completed") this.ev("pulse", "Long run record (L2 only)", { kind: "note", run_id: run.run_id,
      text: "Genie Pulse reads incidents/watch/ on every poll: Run monitor → Long runs shows user, bot, task, minutes running, last step and busy / quiet. The user is not contacted." });
  }

  /** Today, without GenieGuard: the bot uploads its own log at the END of a run – if it reaches the end. */
  async today(run, r) {
    const ft = classify(r);
    const key = `BOT_LOG/${run.bot}/${run.task}/${run.started.getFullYear()}/${MONTHS[run.started.getMonth()]}/${path.basename(run.logFile)}`;
    if (r.hung) {
      this.ev("s3", "Nothing arrives", { kind: "missing", run_id: run.run_id, text: "The bot is frozen, so its end-of-run upload never happens." });
      this.ev("pulse", "Genie Pulse sees nothing", { kind: "blind", run_id: run.run_id, text: "No log, no incident, no answer." });
      this.ev("user", "Stuck: frozen window", { kind: "stuck", run_id: run.run_id, text: "The user waits, then kills the bot in Task Manager and phones support. Support has no log." });
    } else {
      this.ev("s3", ft ? "Log uploaded at the end (today)" : "Log uploaded at the end", { kind: "today", run_id: run.run_id,
        text: `${key}\n(Not uploaded in this demo – shown for comparison.)\nNo run ID, no exit code, no PC or mode details.` });
      if (ft) {
        this.ev("pulse", "Found later, if at all", { kind: "late", run_id: run.run_id, text: "Only when someone scans the BOT_LOG folder. No way to send the answer back to the user." });
        this.ev("user", ft === "CRASH" ? "The bot just disappeared" : "Error message, no next step", { kind: "stuck", run_id: run.run_id,
          text: "The user does not know if it is their problem or a system problem, so they raise a ticket or call support." });
      } else {
        this.ev("user", "Run finished", { kind: "ok", run_id: run.run_id, text: "Nothing to do." });
      }
    }
    return { run_id: run.run_id, failure_type: ft };
  }

  /** After the bot ends (or is stopped): report a rerun result, upload a failure, wait for the answer. */
  async afterRun(run, r) {
    const ft = classify(r);
    if (run.parent_run_id) {
      // FR-12: the result of a rerun is reported against the FAILED run (file named after the parent run ID)
      await this.putJson(`incidents/outcome/${run.parent_run_id}.json`, {
        run_id: run.parent_run_id, result: ft ? "failed" : "success", rerun_run_id: run.run_id,
        trigger: run.trigger ?? "user", exit_code: r.exitCode ?? -1,
      }, run.parent_run_id, ft ? "The rerun failed again – reported against the earlier run." : "The rerun worked – Genie Pulse can close the incident and learn the fix worked.");
      const w = this.runs.get(run.parent_run_id);
      if (w) w.watching = false;
    }
    await this.report(run, { phase: ft ? (r.hung ? "hung" : "failed") : r.exitCode === 2 ? "partial" : "completed", silent: 0, busy: true, long: r.long });
    if (r.long && ft) this.ev("guard", "The long run ended in an error", { kind: "note", run_id: run.run_id,
      text: "The failure is uploaded with the SAME run ID, so Genie Pulse joins it to the Long run record: one incident, with the waiting history." });
    if (!ft) {
      this.ev("guard", "Clean run – nothing uploaded", { kind: "clean", run_id: run.run_id, text: "Exit code 0, no [ERROR] line. Genie Pulse is not involved." });
      this.ev("user", "Run finished", { kind: "ok", run_id: run.run_id, text: run.parent_run_id ? "The earlier problem is solved." : "Nothing to do." });
      return { run_id: run.run_id, failure_type: null };
    }
    this.ev("guard", `Failure: ${ft}`, { kind: "failure", run_id: run.run_id,
      text: { ERROR_EXIT: `Exit code ${r.exitCode}${r.log.errors.length ? ` and ${r.log.errors.length} [ERROR] line(s)` : ""}.`,
        HANG: "Stopped after hanging.", CRASH: `Exit code ${r.exitCode}, no error line and no "Bot Run Completed" – the bot crashed.` }[ft] });
    await this.upload(run, r, ft);
    this.ev("user", "Checking the problem…", { kind: "waiting", run_id: run.run_id, text: "GenieGuard's window opens on top of the bot, even if the bot window is frozen." });
    await this.waitForAnswer(run.run_id);
    return { run_id: run.run_id, failure_type: ft };
  }

  /** FR-6..FR-8: log.txt FIRST, then meta.json – meta.json's arrival tells Genie Pulse the upload is complete. */
  async upload(run, r, failure_type) {
    const base = `incidents/incoming/${run.run_id}`;
    const MAX = 20 * 1024 * 1024;
    const body = Buffer.from(r.text, "utf8");
    await this.store.put(`${base}/log.txt`, body.length > MAX ? body.subarray(body.length - MAX) : body);
    this.ev("s3", `${run.run_id.slice(0, 8)}…/log.txt`, { kind: "file", dir: "up", run_id: run.run_id,
      file: { key: `${base}/log.txt`, body: r.text }, text: `Step 1 of 2: the bot's log as written so far (${r.log.lines.length} lines).` });
    const meta = {
      run_id: run.run_id,                       // FR-2  created by GenieGuard at the start
      parent_run_id: run.parent_run_id,         // FR-11 the failed run this one repeats, else null
      bot: run.bot, task: run.task,             //       from the wrapper's task menu choice
      bot_version: "4.2.1",                     //       from the bot .exe's file version
      user_id: this.user,                       //       Windows login = employee number
      machine: this.machine,                    //       Environment.MachineName
      mode: run.mode,                           //       attended | unattended (scheduler / wrapper flag)
      failure_type,                             //       ERROR_EXIT | HANG | CRASH | KILLED
      exit_code: r.exitCode,                    //       Process.ExitCode (null when GenieGuard stopped a hung bot)
      last_step: r.log.lastStep,                //       last [INFO] line
      write_step_reached: r.log.writeStepReached, //     did it start writing to ICON? (is a rerun safe?)
      started_at: iso(run.started), ended_at: iso(r.ended),
      utc_offset: utcOffset(run.started),       // FR-24 the PC's time zone
      ...(this.simulated ? { simulated: true } : {}), // demo runs never count as proof that a fix worked
    };
    await this.putJson(`${base}/meta.json`, meta, run.run_id, "Step 2 of 2: run details. Its arrival tells Genie Pulse the upload is complete.");
  }

  /** FR-9: wait for incidents/status/<run_id>.json, show it, and keep re-reading it (FR-20, FR-21). */
  async waitForAnswer(run_id) {
    const key = `incidents/status/${run_id}.json`;
    const w = this.runs.get(run_id);
    const t0 = Date.now();
    this.ev("pulse", "Genie Pulse picks up the upload", { kind: "poll", run_id, text: "It checks incidents/incoming/ every 15–30 s, masks personal data, then diagnoses: rules → known issues → knowledge base → AI (on its own server)." });
    let last = "";
    w.watching = true;
    while (w.watching) {
      const b = await this.store.get(key);
      if (b && b.toString() !== last) {
        last = b.toString();
        const a = JSON.parse(last);
        const first = !w.answer;
        w.answer = a;
        if (first) {
          this.ev("pulse", `Diagnosed: ${a.answered_by ?? a.source ?? ""}`, { kind: "diagnosed", run_id,
            text: [a.title, ...(a.trace ?? []).map((s) => `· ${typeof s === "string" ? s : `${s.step ?? ""} ${s.detail ?? ""}`.trim()}`)].join("\n") });
          this.ev("s3", `status/${run_id.slice(0, 8)}….json`, { kind: "file", dir: "down", run_id, file: { key, body: JSON.stringify(a, null, 2) }, text: "Genie Pulse's answer for the user." });
        } else {
          this.ev("s3", "Answer updated", { kind: "file", dir: "down", run_id, file: { key, body: JSON.stringify(a, null, 2) },
            text: a.state === "FIX_READY" ? "L2 moved the ticket to In Testing / Done: a fix is ready." : a.ticket?.key ? `Ticket ${a.ticket.key}: ${a.ticket.message ?? ""}` : "The answer changed." });
        }
        if (w.run.mode === "unattended") {
          // FR-16: overnight run – no window; raise the ticket automatically when the answer says so
          if (first) this.ev("user", "Overnight run: no window", { kind: "note", run_id, text: "Nobody is at the PC. The user sees the answer next morning in the wrapper." });
          if (first && a.ticket?.auto_submit && !a.ticket?.key) await this.raiseTicket(run_id, { comments: "Overnight run – raised automatically", urgency: "normal" });
          if (first) w.answer = a;
        } else {
          this.ev("user", a.title ?? "Answer", { kind: "answer", run_id, answer: a, first });
        }
      }
      if (!w.answer && Date.now() - t0 > this.answerTimeoutMs) {
        this.ev("user", "No answer yet – Email support offered", { kind: "timeout", run_id, text: "After 2 minutes without an answer GenieGuard offers 'Email support' (FR-9). Is Genie Pulse running and pointed at the same mailbox?" });
        w.watching = false;
        break;
      }
      await sleep(this.pollMs);
    }
  }

  /** FR-10 / FR-21: Raise ticket – or Add me, when someone else's ticket for the same problem is open. */
  async raiseTicket(run_id, { comments = "", urgency = "normal", addMe = false } = {}) {
    await this.putJson(`incidents/submitted/${run_id}.json`, { run_id, user_id: this.user, comments: comments.slice(0, 2000), urgency },
      run_id, addMe ? "Add me: Genie Pulse adds this user's employee number to the open ticket." : "Raise ticket: Genie Pulse raises one Jira ticket (or joins the known issue's ticket).");
    this.ev("user", addMe ? "Added to the ticket – waiting for confirmation" : "Ticket requested – waiting for the ticket number", { kind: "pending", run_id });
  }

  /** FR-11: Rerun = the same task with a NEW run ID and parent_run_id = the failed run. */
  async rerun(run_id, scenario) {
    const w = this.runs.get(run_id);
    if (!w) throw new Error("unknown run");
    this.ev("user", "Rerun clicked", { kind: "action", run_id });
    return this.runTask({ ...w.run, scenario, parentRunId: run_id, guard: true });
  }

  /** FR-12: the user closed the window without rerunning. */
  async decline(run_id) {
    await this.putJson(`incidents/outcome/${run_id}.json`, { run_id, result: "not_rerun", rerun_run_id: null, trigger: "user", exit_code: null },
      run_id, "The user closed the window without rerunning.");
    const w = this.runs.get(run_id);
    if (w) w.watching = false;
  }

  /** FR-20: on wrapper start – re-read the answers of this user's open failures; show "A fix is ready". */
  async checkFixes() {
    const open = await this.getJson(`incidents/users/${this.user}/open.json`);
    const tasks = open?.tasks ?? [];
    this.ev("guard", "Wrapper start: check for fixes", { kind: "preflight",
      text: `incidents/users/${this.user}/open.json – ${tasks.length} open failure(s)`, file: open ? { key: `incidents/users/${this.user}/open.json`, body: JSON.stringify(open, null, 2) } : undefined });
    for (const t of tasks) {
      const a = await this.getJson(`incidents/status/${t.run_id}.json`);
      if (!this.runs.has(t.run_id)) this.runs.set(t.run_id, { run: { run_id: t.run_id, bot: t.bot, task: t.task, mode: "attended", guard: true, started: new Date() } });
      if (a) this.ev("user", a.title ?? t.title, { kind: "answer", run_id: t.run_id, answer: a, first: true });
    }
    return tasks.length;
  }
}
