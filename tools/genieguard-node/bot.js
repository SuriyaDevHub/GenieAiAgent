#!/usr/bin/env node
// A fake Genie Bot. It behaves like a C# WinForms bot from the outside: it writes its log line by line into the task
// folder (real Genie log format) and ends with an exit code – or, for "hang", stops writing and never ends, like a
// bot whose UI thread is frozen; for "slowok" / "slowfail" it works hard for a long time without logging. GenieGuard never talks to it; it only watches the process and the log file.
//
//   node bot.js --scenario locked --bot IM --task "DMDS Bond Set-up" --user 4529001 --log <file> [--step-ms 500]
import { appendFileSync, mkdirSync } from "node:fs";
import path from "node:path";
import { SCENARIOS, START } from "./public/scenarios.js";

const arg = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i > 0 ? process.argv[i + 1] : d; };
const scenario = arg("scenario", "clean");
const bot = arg("bot", "IM");
const task = arg("task", "DMDS Bond Set-up");
const logFile = arg("log");
const stepMs = Number(arg("step-ms", "500"));
if (!logFile) { console.error("--log is required"); process.exit(2); }
mkdirSync(path.dirname(logFile), { recursive: true });

export function stamp(d = new Date()) {
  const p = (n) => String(n).padStart(2, "0");
  const h = d.getHours() % 12 || 12;
  return `${p(d.getMonth() + 1)}/${p(d.getDate())}/${d.getFullYear()} ${h}:${p(d.getMinutes())}:${p(d.getSeconds())} ${d.getHours() < 12 ? "AM" : "PM"}`;
}
const line = (level, msg) => appendFileSync(logFile, `${stamp()}\t[${level}] : ${msg};\r\n`);
const raw = (text) => appendFileSync(logFile, text + "\r\n"); // stack-trace lines carry no timestamp
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
/** Work hard without logging – like processing 20,000 rows on the UI thread. */
async function busy(ms) {
  const end = Date.now() + ms;
  let x = 0;
  while (Date.now() < end) {
    const slice = Date.now() + 40;
    while (Date.now() < slice) x += Math.sqrt(x + 1);
    await new Promise((r) => setImmediate(r));
  }
  return x;
}

const steps = [...START(bot, task), ...(SCENARIOS[scenario] ?? SCENARIOS.clean).steps];
for (const s of steps) {
  if (typeof s === "number") process.exit(s);
  if (s === "HANG") { setInterval(() => {}, 1 << 30); break; } // alive, silent, never ends – like a frozen UI thread
  if (s === "CRASH") process.exit(3); // gone without a last word: no error line, no "Bot Run Completed"
  if (s[0] === "BUSY") { await busy(s[1] * 1000); continue; } // large input: CPU busy, nothing logged (UI thread blocked)
  await sleep(stepMs);
  if (s[0] === "RAW") raw(s[1]); else line(s[0], s[1]);
}
