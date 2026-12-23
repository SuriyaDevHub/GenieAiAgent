#!/usr/bin/env node
// GenieGuard flow demo: runs the reference GenieGuard (guard.js) against a fake bot and the REAL Genie Pulse mailbox,
// and shows every step live in the browser (http://localhost:5174).
//
//   Local folder (Genie Pulse with GENIE_STORAGE_BACKEND=local):
//     node server.js --root ../../backend/data/objectstore
//   S3 (Genie Pulse with GENIE_STORAGE_BACKEND=s3 – same bucket and prefix):
//     node server.js --store s3 --bucket <service bucket> [--prefix uat/] [--endpoint https://...] [--region ...]
//     Credentials: the AWS SDK's usual chain on this PC (AWS_PROFILE, SSO, env). Nothing is stored here.
//
// Options: --port 5174  --user 4529001  --hang-seconds 8  --long-run-seconds 5  --report-seconds 4  --step-ms 500
//          --real (runs are not marked simulated)
import http from "node:http";
import { promises as fs } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { GenieGuard } from "./guard.js";
import { makeStore } from "./store.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const arg = (k, d) => { const i = process.argv.indexOf(`--${k}`); return i > 0 ? process.argv[i + 1] : d; };
const flag = (k) => process.argv.includes(`--${k}`);
const opts = {
  store: arg("store", "local"), root: arg("root", path.join(HERE, "../../backend/data/objectstore")),
  bucket: arg("bucket"), prefix: arg("prefix", ""), endpoint: arg("endpoint"), region: arg("region"),
};
const port = Number(arg("port", "5174"));
const user = arg("user", "4529001");
if (!/^[A-Za-z0-9._-]{1,64}$/.test(user)) throw new Error("--user: letters, digits, . _ - only");

const store = makeStore(opts);
const guard = new GenieGuard({
  store, user, machine: arg("machine", `DEMO-${os.hostname().slice(0, 12).toUpperCase()}`),
  workDir: path.join(os.tmpdir(), "genieguard-demo", "C", "GenieBot", "Tasks"),
  hangSeconds: Number(arg("hang-seconds", "8")), longRunSeconds: Number(arg("long-run-seconds", "5")),
  reportSeconds: Number(arg("report-seconds", "4")), stepMs: Number(arg("step-ms", "500")), simulated: !flag("real"),
});

const history = [];
const clients = new Set();
guard.on("event", (e) => {
  history.push(e);
  if (history.length > 2000) history.shift();
  for (const res of clients) res.write(`data: ${JSON.stringify(e)}\n\n`);
});
const config = { mode: "live", store: store.kind, where: store.where, user, machine: guard.machine, simulated: guard.simulated, hangSeconds: guard.hangSeconds };

const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8" };
const body = (req) => new Promise((ok) => { let b = ""; req.on("data", (c) => { b += c; if (b.length > 1e5) req.destroy(); }); req.on("end", () => { try { ok(JSON.parse(b || "{}")); } catch { ok({}); } }); });
const json = (res, code, doc) => { res.writeHead(code, { "Content-Type": "application/json" }); res.end(JSON.stringify(doc)); };
const fail = (e) => guard.ev("guard", "Error", { kind: "error", text: String(e?.message ?? e) });

http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://x");
  try {
    if (url.pathname === "/api/events") {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
      res.write(`event: config\ndata: ${JSON.stringify(config)}\n\n`);
      for (const e of history) res.write(`data: ${JSON.stringify(e)}\n\n`);
      clients.add(res);
      req.on("close", () => clients.delete(res));
      return;
    }
    if (req.method === "POST" && url.pathname === "/api/run") {
      const b = await body(req);
      guard.runTask({ bot: b.bot || "IM", task: b.task || "DMDS Bond Set-up", scenario: b.scenario || "clean",
        mode: b.mode === "unattended" ? "unattended" : "attended", guard: b.guard !== false }).catch(fail);
      return json(res, 202, { ok: true });
    }
    if (req.method === "POST" && url.pathname === "/api/action") {
      const b = await body(req);
      const rid = String(b.run_id || "");
      if (b.action === "rerun") guard.rerun(rid, b.scenario || "clean").catch(fail);
      else if (b.action === "ticket" || b.action === "addme") guard.raiseTicket(rid, { comments: b.comments || "", urgency: b.urgency === "urgent" ? "urgent" : "normal", addMe: b.action === "addme" }).catch(fail);
      else if (b.action === "close") guard.decline(rid).catch(fail);
      else if (b.action === "fixes") guard.checkFixes().catch(fail);
      else return json(res, 400, { error: "unknown action" });
      return json(res, 202, { ok: true });
    }
    if (req.method === "POST" && url.pathname === "/api/clear") {
      history.length = 0;
      for (const c of clients) c.write("event: clear\ndata: {}\n\n");
      return json(res, 200, { ok: true });
    }
    const file = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
    if (!/^[a-z0-9._-]+$/i.test(file)) return json(res, 404, { error: "not found" });
    const data = await fs.readFile(path.join(HERE, "public", file));
    res.writeHead(200, { "Content-Type": TYPES[path.extname(file)] ?? "application/octet-stream" });
    res.end(data);
  } catch (e) {
    if (e.code === "ENOENT") return json(res, 404, { error: "not found" });
    json(res, 500, { error: String(e.message) });
  }
}).listen(port, "127.0.0.1", () => {
  console.log(`GenieGuard flow demo: http://localhost:${port}`);
  console.log(`Mailbox: ${store.where} (${store.kind}) · user ${user}${guard.simulated ? " · runs marked simulated" : ""}`);
});
