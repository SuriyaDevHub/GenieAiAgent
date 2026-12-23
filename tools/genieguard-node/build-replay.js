#!/usr/bin/env node
// Builds the replay: runs the REAL GenieGuard code (guard.js + bot.js) for every scenario against a stand-in Genie Pulse
// that gives the answers the real Genie Pulse gave (fixtures/pulse-answers.json), records every event, and writes
//   public/replay-data.js          – used by the flow page with ?replay
//   ../../docs/genieguard-flow.html – one self-contained page (no server, no install) to share with anyone
import { promises as fs, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { GenieGuard } from "./guard.js";
import { LocalStore } from "./store.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ANSWERS = JSON.parse(readFileSync(path.join(HERE, "fixtures/pulse-answers.json"), "utf8"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const PACE = { log: 320, s3: 650, pulse: 900, user: 750, guard: 650, bot: 600 };

/** A tiny stand-in for Genie Pulse: answers each upload and each ticket request in the mailbox. */
class StandInPulse {
  constructor(g, store, scenario) { Object.assign(this, { g, store, scenario, seen: new Set(), ticket: 200, lr: new Map() }); }
  async tick() {
    for (const key of await this.store.list("incidents/watch/")) { // long runs: one record per run, L2 only
      const doc = JSON.parse((await this.store.get(key)).toString());
      const run_id = doc.run_id;
      if (!this.lr.has(run_id)) this.lr.set(run_id, { id: this.lr.size + 1, phase: "" });
      const lr = this.lr.get(run_id);
      if (doc.phase === "completed" && lr.phase !== "completed") this.g.ev("pulse", `LR-${lr.id} finished`, { kind: "note", run_id,
        text: "Genie Pulse closes the Long run record as Finished and keeps it, so L2 can answer \"it took 2 hours – is that normal?\". Nothing was sent to the user." });
      lr.phase = doc.phase;
    }
    for (const key of await this.store.list("incidents/incoming/")) {
      if (!key.endsWith("meta.json") || this.seen.has(key)) continue;
      this.seen.add(key);
      const run_id = key.split("/")[2];
      const meta = JSON.parse((await this.store.get(key)).toString());
      if (this.lr.has(run_id)) this.g.ev("pulse", `Failure joined to LR-${this.lr.get(run_id).id}`, { kind: "note", run_id,
        text: "Same run ID as the long run: the incident is created from the log as usual (L1 answer, rerun, ticket) and keeps the long-run history." });
      const scen = meta.parent_run_id && this.scenario.endsWith("_again") ? this.scenario.replace("_again", "") : this.scenario;
      await this.answer(run_id, { ...ANSWERS[scen], run_id, generated_at: new Date().toISOString(), shadow: false });
    }
    for (const key of await this.store.list("incidents/submitted/")) {
      if (this.seen.has(key)) continue;
      this.seen.add(key);
      const run_id = path.basename(key, ".json");
      const k = `GIAT-${++this.ticket}`;
      this.g.ev("pulse", `Jira ticket ${k} raised`, { kind: "ticket", run_id, text: `One ticket for this problem. L2 is emailed. Users Affected: ${this.g.user}.\nThe next user with the same problem gets "Add me to ${k}" instead of a new ticket.` });
      await this.update(run_id, (a) => ({ ...a, ticket: { ...a.ticket, key: k, state: "raised", action: "none", recommended: false,
        message: `Ticket raised – ${k}. Genie support is looking into it; you will get an email when it is fixed.` } }));
    }
  }
  async answer(run_id, a) { await this.store.put(`incidents/status/${run_id}.json`, Buffer.from(JSON.stringify(a, null, 1))); }
  async update(run_id, fn) {
    const key = `incidents/status/${run_id}.json`;
    const a = JSON.parse((await this.store.get(key)).toString());
    await this.answer(run_id, { ...fn(a), updated_at: new Date().toISOString() });
  }
}

async function record(scenario, script) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "gg-replay-"));
  const store = new LocalStore(root);
  const g = new GenieGuard({ store, user: "4529001", machine: "PC-DEMO-01", workDir: path.join(root, "C"), hangSeconds: 2, stepMs: 15, pollMs: 120,
    longRunSeconds: 2, reportSeconds: 3, sampleMs: 400 });
  const pulse = new StandInPulse(g, store, scenario);
  const events = [];
  g.on("event", (e) => events.push(e));
  let stop = false;
  const loop = (async () => { while (!stop) { await pulse.tick(); await sleep(60); } })();
  const until = async (pred, ms = 20000) => { const t = Date.now(); while (!events.some(pred)) { if (Date.now() - t > ms) throw new Error(`${scenario}: timed out`); await sleep(30); } };
  const ctx = { g, pulse, events, until, mark: () => events.length };
  const marks = await script(ctx);
  await sleep(500);
  stop = true; await loop;
  for (const w of g.runs.values()) w.watching = false;
  await fs.rm(root, { recursive: true, force: true });
  // cut the recording into segments: [0, m1) plays first, each later piece after a click
  const cut = (a, b) => events.slice(a, b).map((e) => ({ ...e, at: undefined, dt: PACE[e.kind === "log" ? "log" : e.lane] + (e.kind === "diagnosed" ? 1200 : 0) }));
  const segs = [];
  const bounds = [0, ...marks.map((m) => m.at), events.length];
  for (let i = 0; i < bounds.length - 1; i++) segs.push(cut(bounds[i], bounds[i + 1]));
  let root_ = { events: segs[0] }, node = root_;
  marks.forEach((m, i) => { node.next = { [m.id]: { label: m.label, presenter: m.presenter, events: segs[i + 1] } }; node = node.next[m.id]; });
  return root_;
}

/** Scripts: what the user (and L2) do after each answer. Each step returns a mark where the replay waits for a click. */
const STORIES = {
  clean: async ({ g, until }) => { g.runTask({ scenario: "clean" }); await until((e) => e.kind === "ok"); return []; },
  locked: async ({ g, until, events, mark }) => {
    g.runTask({ scenario: "locked" }); await until((e) => e.kind === "answer");
    const m1 = { at: mark(), id: "rerun", label: "Rerun – it works" };
    g.rerun(events.find((e) => e.kind === "answer").run_id, "clean"); await until((e) => e.kind === "ok");
    return [m1];
  },
  hang: async ({ g, until, events, mark }) => {
    g.runTask({ scenario: "hang" }); await until((e) => e.kind === "answer");
    const m1 = { at: mark(), id: "rerun", label: "Rerun – it works" };
    g.rerun(events.find((e) => e.kind === "answer").run_id, "clean"); await until((e) => e.kind === "ok");
    return [m1];
  },
  api503: async ({ g, pulse, until, events, mark }) => {
    g.runTask({ scenario: "api503" }); await until((e) => e.kind === "answer");
    const rid = events.find((e) => e.kind === "answer").run_id;
    const m1 = { at: mark(), id: "back", presenter: "Pricing API is back" };
    g.ev("pulse", "Pricing API is working again", { kind: "recovered", run_id: rid, text: "The owning team fixed it. Genie Pulse updates the answer of every user who was hit." });
    await pulse.update(rid, (a) => ({ ...a, state: "FIX_READY", title: "Pricing API is working again – please run the task again",
      message: "The system that stopped your task is working again.", user_steps: ["Run the task again."], rerun: { allowed: true, mode: "offer" } }));
    await until((e) => e.kind === "answer" && e.answer.state === "FIX_READY");
    const m2 = { at: mark(), id: "rerun", label: "Rerun now" };
    g.rerun(rid, "clean"); await until((e) => e.kind === "ok");
    return [m1, m2];
  },
  defect: async ({ g, pulse, until, events, mark }) => {
    g.runTask({ scenario: "defect" }); await until((e) => e.kind === "answer");
    const rid = events.find((e) => e.kind === "answer").run_id;
    const m1 = { at: mark(), id: "ticket", label: "Raise ticket" };
    g.raiseTicket(rid, { comments: "Blocked on today's bond set-up", urgency: "urgent" });
    await until((e) => e.kind === "answer" && e.answer.ticket?.key);
    const m2 = { at: mark(), id: "l2", presenter: "L2 fixes the bot and moves GIAT-201 to In Testing" };
    g.ev("pulse", "GIAT-201 moved to In Testing", { kind: "fix", run_id: rid, text: "L2 filled in L2 RCA and L2 Resolution. Genie Pulse emails every affected user once and updates their answers." });
    await pulse.update(rid, (a) => ({ ...a, state: "FIX_READY", title: "A fix is ready – please run the task again",
      message: "Genie support has fixed the problem you had and needs you to check it. Please run the task again.",
      user_steps: ["Run the task again.", "If it works, there is nothing else to do.", "If it fails again, Genie support is told automatically."],
      rerun: { allowed: true, mode: "offer" }, ticket: { ...a.ticket, message: "" } }));
    await until((e) => e.kind === "answer" && e.answer.state === "FIX_READY");
    const m3 = { at: mark(), id: "rerun", label: "Rerun now" };
    g.rerun(rid, "clean"); await until((e) => e.kind === "ok");
    return [m1, m2, m3];
  },
  partial: async ({ g, until, events, mark }) => {
    g.runTask({ scenario: "partial" }); await until((e) => e.kind === "answer");
    const m1 = { at: mark(), id: "close", label: "Close" };
    await g.decline(events.find((e) => e.kind === "answer").run_id); await sleep(200);
    return [m1];
  },
  slowok: async ({ g, until }) => { g.runTask({ scenario: "slowok" }); await until((e) => e.kind === "ok", 60000); return []; },
  slowfail: async ({ g, until, events, mark }) => {
    g.runTask({ scenario: "slowfail" }); await until((e) => e.kind === "answer", 60000);
    const m1 = { at: mark(), id: "rerun", label: "Rerun – it works" };
    g.rerun(events.find((e) => e.kind === "answer").run_id, "clean"); await until((e) => e.kind === "ok");
    return [m1];
  },
  crash: async ({ g, until, events, mark }) => {
    g.runTask({ scenario: "crash" }); await until((e) => e.kind === "answer");
    const rid = events.find((e) => e.kind === "answer").run_id;
    const m1 = { at: mark(), id: "ticket", label: "Raise ticket" };
    g.raiseTicket(rid, { comments: "The bot just closed" }); await until((e) => e.kind === "answer" && e.answer.ticket?.key);
    return [m1];
  },
};

const out = {};
for (const [k, story] of Object.entries(STORIES)) {
  out[k] = {
    guard: await record(k, story),
    noguard: await record(k, async ({ g, until }) => { g.runTask({ scenario: k, guard: false }); await until((e) => ["stuck", "ok"].includes(e.kind), 60000); return []; }),
  };
  console.log("recorded", k);
}
const data = `// Generated by build-replay.js – recorded from guard.js and bot.js. Do not edit.\nwindow.REPLAY = ${JSON.stringify(out)};\n`;
await fs.writeFile(path.join(HERE, "public/replay-data.js"), data);

// one self-contained page
const read = (f) => fs.readFile(path.join(HERE, "public", f), "utf8");
const [html, css, scen, app] = await Promise.all([read("index.html"), read("style.css"), read("scenarios.js"), read("app.js")]);
const js = [scen.replace(/^export /gm, ""), app.replace(/^import .*$/m, "")].join("\n");
const page = html
  .replace('<link rel="stylesheet" href="style.css">', `<style>\n${css}</style>`)
  .replace('<script type="module" src="app.js"></script>', `<script>window.REPLAY_ONLY = true;\n${data}</script>\n<script type="module">\n${js}</script>`);
await fs.writeFile(path.join(HERE, "../../docs/genieguard-flow.html"), page);
console.log("wrote public/replay-data.js and docs/genieguard-flow.html");
