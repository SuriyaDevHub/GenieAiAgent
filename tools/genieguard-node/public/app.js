// Flow page. Two drivers feed the same renderer:
//   live   – events from server.js (the real GenieGuard logic, the fake bot and the REAL Genie Pulse mailbox)
//   replay – events recorded from the same code (replay-data.js), for showing the flow without any server
import { SCENARIOS } from "./scenarios.js";

const $ = (id) => document.getElementById(id);
const LANES = ["user", "bot", "guard", "s3", "pulse"];
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const short = (id) => (id ? `${id.slice(0, 8)}…` : "");

let lastRow = null;         // the last timeline row (bot log lines collapse into one console)
let current = null;         // run shown in the user's screen
const runs = new Map();     // run_id → trail entry
const answers = new Map();  // run_id → latest answer
let driver;

// ── renderer ─────────────────────────────────────────────────────────────────────────
function row(lane) {
  $("empty")?.remove();
  const r = document.createElement("div");
  r.className = "row";
  r.innerHTML = LANES.map((l) => `<div class="cell ${l}"></div>`).join("");
  $("lanes").appendChild(r);
  const box = $("lanes");
  requestAnimationFrame(() => box.scrollTo({ top: box.scrollHeight, behavior: "smooth" }));
  lastRow = { el: r, lane };
  return r.querySelector(`.cell.${lane}`);
}

function card(cell, e, cls = "") {
  const c = document.createElement("div");
  c.className = `ev ${e.lane} ${e.kind ?? ""} ${cls}`;
  const t = new Date(e.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  c.innerHTML = `<div class="ev-h">${e.dir === "up" ? '<span class="arrow up" title="written by GenieGuard">↑</span>' : e.dir === "down" ? '<span class="arrow down" title="written by Genie Pulse">↓</span>' : ""}<b>${esc(e.title)}</b><span class="t">${t}</span></div>${e.text ? `<div class="ev-b">${esc(e.text).replace(/\n/g, "<br>")}</div>` : ""}`;
  if (e.file) {
    c.classList.add("clickable");
    c.tabIndex = 0;
    c.title = "Show the file";
    const open = () => showFile(e.file, e.text);
    c.addEventListener("click", open);
    c.addEventListener("keydown", (k) => (k.key === "Enter" || k.key === " ") && open());
  }
  cell.appendChild(c);
  return c;
}

function handle(e) {
  if (e.lane === "bot" && e.kind === "log") {
    let con = lastRow?.lane === "bot" && lastRow.el.querySelector(`.console[data-run="${e.run_id}"]`);
    if (!con) {
      const cell = row("bot");
      con = document.createElement("div");
      con.className = "ev bot console";
      con.dataset.run = e.run_id;
      con.innerHTML = `<div class="ev-h"><b>Writes its log</b><span class="t">line by line</span></div><pre></pre>`;
      cell.appendChild(con);
    }
    const pre = con.querySelector("pre");
    pre.insertAdjacentHTML("beforeend", `<span class="lv ${esc(e.level)}">${esc(e.title)}</span>\n`);
    pre.scrollTop = pre.scrollHeight;
    botScreen(e);
    return;
  }
  card(row(e.lane), e);
  trail(e);
  if (e.lane === "bot" && e.kind === "start") { current = e.run_id; botStart(e); }
  if (e.kind === "hang" || e.kind === "frozen" || e.kind === "longrun") $("botNr").hidden = false; // busy on the UI thread looks frozen too
  if (e.lane === "bot" && e.kind === "log" && !$("botNr").hidden && e.run_id === current) $("botNr").hidden = true;
  if (e.kind === "answer") { answers.set(e.run_id, e.answer); showAnswer(e.run_id, e.answer); }
  if (e.kind === "waiting") showWaiting(e.run_id);
  if (e.kind === "pending") { const w = $("gwBody").querySelector(".pending"); if (w) w.textContent = e.title; }
  if (e.kind === "stuck" || e.kind === "timeout") showNoGuard(e);
  if (e.kind === "ok" && e.run_id === current) {
    botDone();
    if (/earlier problem/.test(e.text ?? "")) {
      $("guardWin").hidden = false;
      $("gwBody").innerHTML = `<h3 class="good">It worked</h3><p>The task ran without errors. Genie support is told automatically – nothing else to do.</p><div class="btns"><button onclick="this.closest('.win').hidden=true">Close</button></div>`;
    } else $("guardWin").hidden = true;
  }
  if (e.kind === "action") { $("gwBody").innerHTML = `<p class="spin">Running the task again…</p>`; }
}

// ── user's screen ────────────────────────────────────────────────────────────────────
function botStart(e) {
  const [bt] = e.title.split(" started");
  $("botTitle").textContent = `${bt.split(" · ")[0]} Bot – ${bt.split(" · ")[1] ?? ""}`;
  $("botLog").textContent = "";
  $("botNr").hidden = true;
  $("botWin").classList.remove("done");
}
function botScreen(e) {
  const l = $("botLog");
  l.textContent = (l.textContent + e.title + "\n").split("\n").slice(-7).join("\n");
}
function botDone() { $("botWin").classList.add("done"); }

function showWaiting(run_id) {
  $("guardWin").hidden = false;
  $("gwRun").textContent = `run ${short(run_id)}`;
  $("gwBody").innerHTML = `<p class="spin">Checking the problem…</p><p class="muted small">Genie Pulse usually answers in 15–60 seconds.</p>`;
}

function showNoGuard(e) {
  $("guardWin").hidden = false;
  $("gwRun").textContent = "";
  $("gwBody").innerHTML = `<p class="${e.kind === "stuck" ? "bad" : ""}"><b>${esc(e.title)}</b></p><p>${esc(e.text)}</p>`;
}

function showAnswer(run_id, a) {
  const w = $("gwBody");
  $("guardWin").hidden = false;
  $("gwRun").textContent = `run ${short(run_id)}`;
  const tk = a.ticket ?? {};
  const fix = a.state === "FIX_READY";
  const acts = driver.actionsFor(run_id, a);
  w.innerHTML = `
    ${a.shadow ? `<p class="shadow">Pilot is in <b>shadow mode</b>: the real GenieGuard would show nothing yet. Shown here for the demo.</p>` : ""}
    ${a.dependency_incident ? `<p class="outage">${esc(a.dependency_incident.dependency)} is down – support knows.</p>` : ""}
    <h3 class="${fix ? "good" : ""}">${esc(a.title)}</h3>
    ${a.ai_generated ? `<span class="ai">AI suggestion – not verified</span>` : ""}
    <p>${esc(a.message)}</p>
    ${a.user_steps?.length ? `<ol>${a.user_steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>` : ""}
    ${a.owner ? `<p class="small"><b>Who fixes this:</b> ${esc(a.owner)}</p>` : ""}
    ${tk.message ? `<p class="tk">${esc(tk.message)}</p>` : tk.key ? `<p class="tk">Ticket ${esc(tk.key)} – Genie support is on it.</p>` : ""}
    <p class="small muted">Answered by: ${esc(a.answered_by ?? a.source ?? "")}</p>
    <div class="btns">${acts.map((x) => `<button class="${x.primary ? "primary" : ""}" data-act="${x.id}">${esc(x.label)}</button>`).join("")}</div>
    <p class="pending small muted"></p>`;
  w.querySelectorAll("button[data-act]").forEach((b) => b.addEventListener("click", () => {
    w.querySelectorAll("button").forEach((x) => (x.disabled = true));
    driver.act(run_id, b.dataset.act);
  }));
}

// ── file viewer and run trail ────────────────────────────────────────────────────────
function showFile(f, why) {
  $("fileCard").hidden = false;
  $("fileKey").textContent = f.key;
  $("fileWhy").textContent = why ?? "";
  $("fileBody").textContent = f.body;
  $("fileCard").scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function trail(e) {
  if (!e.run_id) return;
  let r = runs.get(e.run_id);
  if (!r && (e.kind === "runid" || e.kind === "start")) {
    r = { id: e.run_id, items: [] };
    runs.set(e.run_id, r);
  }
  if (!r) return;
  const add = (t, cls = "") => r.items.push(`<span class="${cls}">${esc(t)}</span>`);
  if (e.kind === "runid" && /parent_run_id = (\w+)/.test(e.text)) add(`rerun of ${short(e.text.match(/parent_run_id = (\w+)/)[1])}`, "par");
  if (e.kind === "absent") add("no run ID today", "bad");
  if (e.kind === "failure") add(e.title.replace("Failure: ", ""), "bad");
  if (e.kind === "clean") add("clean", "good");
  if (e.kind === "longrun" && e.lane === "guard") add("long run – watched", "par");
  if (e.kind === "file" && /watch\//.test(e.file?.key ?? "") && /"phase": "completed"/.test(e.file.body)) add("finished after a long run", "good");
  if (e.kind === "diagnosed") add(e.title.replace("Diagnosed: ", "answered by "));
  if (e.kind === "answer" && e.answer?.ticket?.key && !r.items.join("").includes(e.answer.ticket.key)) add(e.answer.ticket.key, "tk");
  if (e.kind === "answer" && e.answer?.state === "FIX_READY") add("fix ready", "good");
  if (e.kind === "file" && /outcome\//.test(e.file?.key ?? "")) { const o = JSON.parse(e.file.body); add(`outcome: ${o.result}`, o.result === "success" ? "good" : "bad"); }
  if (e.kind === "missing") add("nothing uploaded", "bad");
  $("trail").innerHTML = [...runs.values()].map((x) => `<li><code>${esc(x.id)}</code><div>${x.items.join(" → ") || '<span class="muted">running…</span>'}</div></li>`).join("");
}

function clearAll() {
  $("lanes").innerHTML = `<div class="empty" id="empty">Run a task above.</div>`;
  runs.clear(); answers.clear(); lastRow = null; current = null;
  $("trail").innerHTML = '<li class="muted">No runs yet</li>';
  $("guardWin").hidden = true; $("fileCard").hidden = true;
  $("botLog").textContent = "Not started"; $("botNr").hidden = true;
}

// ── drivers ──────────────────────────────────────────────────────────────────────────
const live = {
  name: "live",
  start() {
    const es = new EventSource("api/events");
    es.addEventListener("config", (m) => {
      const c = JSON.parse(m.data);
      $("mode").innerHTML = `<span class="pill live">LIVE</span> ${c.store === "s3" ? "S3" : "Local folder"}: <code>${esc(c.where)}</code> · user ${esc(c.user)}`;
      $("footMode").textContent = `live – the real Genie Pulse answers from the same mailbox${c.simulated ? " (runs marked simulated)" : ""}`;
    });
    es.addEventListener("clear", clearAll);
    es.onmessage = (m) => handle(JSON.parse(m.data));
    es.onerror = () => { $("mode").innerHTML = '<span class="pill off">OFFLINE</span> server.js is not running'; };
  },
  post: (url, b) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) }),
  run(scenario) { this.post("api/run", { scenario, guard: $("guardOn").checked, mode: $("overnight").checked ? "unattended" : "attended" }); },
  actionsFor(run_id, a) {
    const tk = a.ticket ?? {};
    const out = [];
    if (a.rerun?.allowed !== false) {
      out.push({ id: "rerun:clean", label: a.state === "FIX_READY" ? "Rerun now" : "Rerun – it works", primary: true });
      out.push({ id: "rerun:same", label: "Rerun – fails again" });
    }
    if (tk.action === "add_me") out.push({ id: "addme", label: `Add me to ${tk.key}` });
    else if (tk.recommended && !tk.key && tk.state !== "already_on") out.push({ id: "ticket", label: "Raise ticket" });
    out.push({ id: "close", label: "Close" });
    return out;
  },
  act(run_id, id) {
    const [action, which] = id.split(":");
    const scen = which === "same" ? lastScenario : "clean";
    this.post("api/action", { run_id, action, scenario: scen, comments: action === "ticket" ? "Blocked on today's set-up" : "" });
  },
  fixes() { this.post("api/action", { action: "fixes" }); },
  clear() { this.post("api/clear", {}); },
};

const replay = {
  name: "replay",
  speed: 1,
  timers: [],
  start() {
    $("mode").innerHTML = `<span class="pill rec">REPLAY</span> recorded from the same GenieGuard code – no server needed`;
    $("footMode").textContent = "replay – recorded runs; start server.js for the live version against Genie Pulse";
  },
  play(seg, base = Date.now()) {
    this.seg = seg;
    let t = 0;
    for (const e of seg.events) {
      t += Math.min(e.dt, 1600) / this.speed;
      this.timers.push(setTimeout(() => handle({ ...e, at: new Date(base + t).toISOString() }), t));
    }
    this.timers.push(setTimeout(() => this.presenter(seg), t + 50));
  },
  run(scenario) {
    this.timers.forEach(clearTimeout); this.timers = [];
    clearAll();
    const s = window.REPLAY?.[scenario]?.[$("guardOn").checked ? "guard" : "noguard"];
    if (s) this.play(s);
  },
  presenter(seg) {
    const extra = Object.entries(seg.next ?? {}).filter(([, v]) => v.presenter);
    if (!extra.length) return;
    const cell = row("pulse");
    const box = document.createElement("div");
    box.className = "ev pulse presenter";
    box.innerHTML = `<div class="ev-h"><b>Meanwhile, at Genie support</b></div>` + extra.map(([k, v]) => `<button data-k="${k}">${esc(v.presenter)}</button>`).join(" ");
    box.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => { box.querySelectorAll("button").forEach((x) => (x.disabled = true)); this.play(seg.next[b.dataset.k]); }));
    cell.appendChild(box);
  },
  actionsFor(run_id) {
    return Object.entries(this.seg?.next ?? {}).filter(([, v]) => !v.presenter).map(([k, v], i) => ({ id: k, label: v.label, primary: i === 0 }));
  },
  act(run_id, id) { this.timers.forEach(clearTimeout); this.timers = []; this.play(this.seg.next[id]); },
  fixes() {},
  clear() { this.timers.forEach(clearTimeout); this.timers = []; clearAll(); },
};

// ── controls ─────────────────────────────────────────────────────────────────────────
let lastScenario = "clean";
function controls() {
  $("scenarios").innerHTML = Object.entries(SCENARIOS).map(([k, s]) => `<button data-s="${k}" title="${esc(s.hint)}">${esc(s.label)}</button>`).join("");
  $("scenarios").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    lastScenario = b.dataset.s;
    $("scenHint").innerHTML = `<b>${esc(SCENARIOS[lastScenario].label)}:</b> ${esc(SCENARIOS[lastScenario].hint)}`;
    driver.run(lastScenario);
  }));
  const g = () => { $("guardLabel").textContent = $("guardOn").checked ? "GenieGuard on" : "GenieGuard off (today)"; document.body.classList.toggle("noguard", !$("guardOn").checked); };
  $("guardOn").addEventListener("change", g); g();
  $("fixes").addEventListener("click", () => driver.fixes());
  $("clear").addEventListener("click", () => driver.clear());
  $("fileClose").addEventListener("click", () => ($("fileCard").hidden = true));
}

const wantReplay = !!window.REPLAY_ONLY || new URLSearchParams(location.search).has("replay") || location.protocol === "file:";
driver = wantReplay ? replay : live;
if (wantReplay && !window.REPLAY) {
  try { await import("./replay-data.js"); } catch { $("mode").textContent = "replay-data.js missing – run `npm run replay`"; }
}
if (driver === replay) { $("fixes").hidden = true; }
controls();
driver.start();
