import { test } from "node:test";
import assert from "node:assert/strict";
import os from "node:os";
import path from "node:path";
import { mkdtempSync } from "node:fs";
import { GenieGuard, classify, logName, newRunId, readLog } from "../guard.js";
import { LocalStore } from "../store.js";

test("run ID is what Genie Pulse accepts (8–64 letters/digits/_-, starts with a letter or digit)", () => {
  const id = newRunId();
  assert.match(id, /^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$/);
  assert.notEqual(id, newRunId());
});

test("log name follows the bot's own format", () => {
  assert.equal(logName("4529001", new Date(2026, 11, 16, 10, 12, 3)), "4529001_Log_16Dec2026 10.12.03_AM.txt");
});

test("failure types", () => {
  const log = (t) => readLog(t);
  const ok = "01/01/2027 9:00:00 AM\t[INFO] : Bot Run Completed;";
  const err = "01/01/2027 9:00:00 AM\t[ERROR] : boom;";
  assert.equal(classify({ exitCode: 0, hung: false, log: log(ok) }), null);
  assert.equal(classify({ exitCode: 1, hung: false, log: log(err) }), "ERROR_EXIT");
  assert.equal(classify({ exitCode: 0, hung: false, log: log(err + "\n" + ok.replace("Completed", "Partially Completed")) }), "ERROR_EXIT");
  assert.equal(classify({ exitCode: 3, hung: false, log: log("01/01/2027 9:00:00 AM\t[INFO] : Saving;") }), "CRASH");
  assert.equal(classify({ exitCode: null, hung: true, log: log("") }), "HANG");
  const data = "01/01/2027 9:00:00 AM\t[WARNING] [DATA] : Row 4: ISIN missing;\n01/01/2027 9:00:01 AM\t[INFO] : Bot Run Partially Completed;";
  assert.equal(classify({ exitCode: 2, hung: false, log: log(data) }), null); // data warnings only: not a failure
});

class Recording extends LocalStore {
  constructor(root) { super(root); this.order = []; }
  async put(key, body) { this.order.push(key); return super.put(key, body); }
}

test("a hung bot is stopped and its log uploaded – log.txt first, then meta.json", async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "gg-test-"));
  const store = new Recording(root);
  const g = new GenieGuard({ store, user: "4529001", workDir: path.join(root, "C"), hangSeconds: 1, startupSeconds: 10, stepMs: 10, pollMs: 50, answerTimeoutMs: 300 });
  const r = await g.runTask({ scenario: "hang" });
  assert.equal(r.failure_type, "HANG");
  const inc = store.order.filter((k) => k.startsWith("incidents/incoming/"));
  assert.deepEqual(inc.map((k) => path.basename(k)), ["log.txt", "meta.json"]);
  const meta = JSON.parse((await store.get(inc[1])).toString());
  assert.equal(meta.run_id, r.run_id);
  assert.equal(meta.failure_type, "HANG");
  assert.equal(meta.exit_code, null);
  assert.match(meta.utc_offset, /^[+-]\d\d:\d\d$/);
  assert.equal(meta.simulated, true);
});

test("a rerun reports the outcome against the failed run", async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "gg-test-"));
  const store = new LocalStore(root);
  const g = new GenieGuard({ store, user: "4529001", workDir: path.join(root, "C"), hangSeconds: 2, stepMs: 5, pollMs: 50, answerTimeoutMs: 200 });
  const failed = await g.runTask({ scenario: "locked" });
  const again = await g.rerun(failed.run_id, "clean");
  const out = JSON.parse((await store.get(`incidents/outcome/${failed.run_id}.json`)).toString());
  assert.deepEqual([out.result, out.rerun_run_id], ["success", again.run_id]);
  assert.equal(await store.get(`incidents/incoming/${again.run_id}/meta.json`), null); // a clean run uploads nothing
});

test("a busy bot with a silent log is a long run: reported, never stopped, closed as completed", { skip: process.platform !== "linux" && process.platform !== "win32" }, async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), "gg-test-"));
  const store = new Recording(root);
  const g = new GenieGuard({ store, user: "4529001", workDir: path.join(root, "C"), hangSeconds: 2, startupSeconds: 10, stepMs: 10, pollMs: 50,
    answerTimeoutMs: 300, longRunSeconds: 1, reportSeconds: 1, sampleMs: 300 });
  const r = await g.runTask({ scenario: "slowok" });
  assert.equal(r.failure_type ?? null, null); // busy for 16 s with hangSeconds 2 – still not stopped
  assert.ok(!store.order.some((k) => k.startsWith("incidents/incoming/")));
  const key = `incidents/watch/${r.run_id}.json`;
  assert.ok(store.order.filter((k) => k === key).length >= 3); // rewritten on every report
  const last = JSON.parse((await store.get(key)).toString());
  assert.equal(last.phase, "completed");
  assert.equal(last.progress, "20000 / 20000");
});
