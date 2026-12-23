import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Select } from "@fluentui/react-components";

// Run monitor → Overview: five plain-SVG charts. Colours = run results (validated for colour-blind separation);
// identity never relies on colour alone: every chart has a legend, a hover tooltip and a "Show as table" switch.

export type Group = "ok" | "part" | "cancel" | "bad" | "lost" | "running";
export const GROUPS: { k: Group; label: string }[] = [
  { k: "ok", label: "Completed" }, { k: "part", label: "Partially completed" }, { k: "bad", label: "Failed or stopped" },
  { k: "cancel", label: "Cancelled by the user" }, { k: "lost", label: "Lost contact" }, { k: "running", label: "Still running" },
];
export interface DayRow { day: string; ok: number; part: number; cancel: number; bad: number; lost: number; running: number }
export interface TlRun { id: number; start: number; minutes: number; label: string; group: Group; result: string; is_long: boolean; incident_id: number | null; link: string }
export interface Timeline { day: string; days: string[]; lane_kind: string; lanes: { lane: string; runs: TlRun[] }[] }
export interface DurTask { task: string; runs: number; median: number; p90: number; max: number; points: { id: number; m: number; slow: boolean; link: string }[] }
export interface Cell { runs: number; bad: number }
export interface Failing { task: string; runs: number; failed: number; rate: number }

const mins = (m: number) => (m <= 0 ? "0" : m < 1 ? "under 1 min" : m < 60 ? `${Math.round(m)} min` : `${Math.floor(m / 60)} h ${String(Math.round(m % 60)).padStart(2, "0")} min`);
const hhmm = (m: number) => `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(Math.floor(m % 60)).padStart(2, "0")}`;
const dayLabel = (d: string) => new Date(`${d}T12:00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
const WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/** A card with a title, a one-line question, the chart and its table twin. */
export function ChartCard({ title, ask, children, table, extra }: { title: string; ask: string; children: React.ReactNode; table: React.ReactNode; extra?: React.ReactNode }) {
  const [asTable, setAsTable] = useState(false);
  return (
    <section className="card rc-card">
      <div className="rc-head">
        <div><h3>{title}</h3><p className="muted small">{ask}</p></div>
        <div className="rc-tools">{extra}<Button size="small" appearance="subtle" onClick={() => setAsTable(!asTable)}>{asTable ? "Show as chart" : "Show as table"}</Button></div>
      </div>
      {asTable ? <div className="table-scroll">{table}</div> : children}
    </section>
  );
}

export function Legend({ only }: { only?: Group[] }) {
  return <p className="rc-legend small">{GROUPS.filter((g) => !only || only.includes(g.k)).map((g) => <span key={g.k}><i className={`rc-sw rc-${g.k}`} />{g.label}</span>)}</p>;
}

/** The chart's real width in pixels, so one SVG unit = one pixel and text stays 11–12 px at any card width. */
function useWidth(): [React.RefObject<HTMLDivElement>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(700);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(320, Math.floor(e.contentRect.width))));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

/** Hover tooltip: one absolutely positioned box inside the chart. */
function useTip() {
  const [tip, setTip] = useState<{ x: number; y: number; text: string } | null>(null);
  const el = tip && <div className="rc-tip" style={{ left: tip.x, top: tip.y }}>{tip.text.split("\n").map((l, i) => <div key={i} className={i ? "" : "rc-tip-h"}>{l}</div>)}</div>;
  const on = (e: React.MouseEvent, text: string) => {
    const box = (e.currentTarget.closest(".rc-plot") as HTMLElement).getBoundingClientRect();
    setTip({ x: Math.min(e.clientX - box.left + 12, box.width - 220), y: e.clientY - box.top + 12, text });
  };
  return { el, on, off: () => setTip(null) };
}

// ── 1. runs per day ───────────────────────────────────────────────────────────────────────────────
const STACK: Group[] = ["ok", "part", "cancel", "bad", "lost", "running"];
export function RunsPerDay({ rows, onDay }: { rows: DayRow[]; onDay: (d: string) => void }) {
  const t = useTip();
  const [ref, W0] = useWidth();
  const W = W0, H = 200, L = 32, B = 22;
  const max = Math.max(1, ...rows.map((r) => STACK.reduce((a, k) => a + r[k], 0)));
  const step = niceStep(max);
  const top = Math.ceil(max / step) * step;
  const bw = Math.max(3, Math.min(28, (W - L) / rows.length - 4));
  const x = (i: number) => L + ((W - L) / rows.length) * (i + 0.5) - bw / 2;
  const y = (v: number) => (H - B) * (1 - v / top);
  const every = Math.ceil(rows.length / 12);
  return (
    <div className="rc-plot" ref={ref}>
      <svg viewBox={`0 0 ${W} ${H}`} className="rc-svg" role="img" aria-label="Runs per day by result">
        {Array.from({ length: top / step + 1 }, (_, i) => i * step).map((v) => (
          <g key={v}><line x1={L} x2={W} y1={y(v)} y2={y(v)} className="rc-grid" /><text x={L - 6} y={y(v) + 4} className="rc-axis" textAnchor="end">{v}</text></g>))}
        {rows.map((r, i) => {
          let acc = 0;
          const total = STACK.reduce((a, k) => a + r[k], 0);
          const segs = STACK.filter((k) => r[k]).map((k) => { const y0 = acc; acc += r[k]; return { k, y0, v: r[k] }; });
          return (
            <g key={r.day} className="rc-hit" onClick={() => total && onDay(r.day)} onMouseMove={(e) => t.on(e, `${dayLabel(r.day)} – ${total} run${total === 1 ? "" : "s"}\n${STACK.filter((k) => r[k]).map((k) => `${GROUPS.find((g) => g.k === k)!.label}: ${r[k]}`).join("\n")}${total ? "\nClick to list them" : ""}`)} onMouseLeave={t.off}>
              <rect x={x(i) - 2} y={0} width={bw + 4} height={H - B} fill="transparent" />
              {segs.map((s, j) => {
                const h = (H - B) * (s.v / top);
                const yy = y(s.y0 + s.v) + (j ? 1 : 0);
                return <rect key={s.k} x={x(i)} y={yy} width={bw} height={Math.max(1, h - (j ? 1 : 0))} rx={j === segs.length - 1 ? 3 : 0} className={`rc-${s.k}`} />;
              })}
              {i % every === 0 && <text x={x(i) + bw / 2} y={H - 6} className="rc-axis" textAnchor="middle">{dayLabel(r.day)}</text>}
            </g>);
        })}
        <line x1={L} x2={W} y1={H - B} y2={H - B} className="rc-base" />
      </svg>
      {t.el}
    </div>
  );
}
function niceStep(max: number) { const raw = max / 4; const p = 10 ** Math.floor(Math.log10(Math.max(raw, 1))); return [1, 2, 5, 10].map((m) => m * p).find((s) => s >= raw) ?? p * 10; }

// ── 2. one day's timeline ─────────────────────────────────────────────────────────────────────────
export function DayTimeline({ tl, onDay }: { tl: Timeline; onDay: (d: string) => void }) {
  const nav = useNavigate();
  const t = useTip();
  const all = tl.lanes.flatMap((l) => l.runs);
  const from = all.length ? Math.max(0, Math.floor((Math.min(...all.map((r) => r.start)) - 30) / 60) * 60) : 8 * 60;
  const to = all.length ? Math.min(24 * 60, Math.ceil((Math.max(...all.map((r) => r.start + r.minutes)) + 30) / 60) * 60) : 18 * 60;
  const [ref, W0] = useWidth();
  const W = W0, LANE = 26, L = 150, top = 20;
  const H = top + Math.max(1, tl.lanes.length) * LANE + 4;
  const x = (m: number) => L + ((W - L - 8) * (Math.min(Math.max(m, from), to) - from)) / Math.max(60, to - from);
  const hours = Array.from({ length: (to - from) / 60 + 1 }, (_, i) => from + i * 60);
  const tick = Math.ceil(hours.length / 12);
  return (
    <div className="rc-plot" ref={ref}>
      <div className="row rc-daypick">
        <Select size="small" value={tl.day} onChange={(_, d) => onDay(d.value)} aria-label="Day">
          {(tl.days.includes(tl.day) ? tl.days : [...tl.days, tl.day]).slice().reverse().map((d) => <option key={d} value={d}>{dayLabel(d)}</option>)}
        </Select>
        <span className="muted small">One lane per {tl.lane_kind}; each bar is one run from its start to its end. Overlapping bars in a lane = runs at the same time.</span>
      </div>
      {tl.lanes.length === 0 ? <p className="muted">No runs on this day.</p> : (
        <svg viewBox={`0 0 ${W} ${H}`} className="rc-svg" role="img" aria-label="Runs on one day, by lane">
          {hours.map((h, i) => (
            <g key={h}><line x1={x(h)} x2={x(h)} y1={top - 4} y2={H} className="rc-grid" />{i % tick === 0 && <text x={x(h)} y={12} className="rc-axis" textAnchor="middle">{hhmm(h)}</text>}</g>))}
          {tl.lanes.map((l, i) => {
            // runs that overlap in one lane are drawn in thinner sub-rows so both stay visible
            const rows: number[] = [];
            const placed = l.runs.slice().sort((a, b) => a.start - b.start).map((r) => {
              let k = rows.findIndex((end) => end <= r.start);
              if (k < 0) { k = rows.length; rows.push(0); }
              rows[k] = r.start + r.minutes;
              return { r, k };
            });
            const sub = Math.max(1, rows.length);
            const h = (LANE - 6) / sub;
            return (
              <g key={l.lane}>
                <text x={L - 8} y={top + i * LANE + LANE / 2 + 4} className="rc-lane" textAnchor="end">{l.lane.length > 22 ? `${l.lane.slice(0, 21)}…` : l.lane}</text>
                <line x1={L} x2={W} y1={top + (i + 1) * LANE} y2={top + (i + 1) * LANE} className="rc-grid" />
                {placed.map(({ r, k }) => (
                  <rect key={r.id} x={x(r.start)} y={top + i * LANE + 3 + k * h} width={Math.max(8, x(r.start + r.minutes) - x(r.start))} height={Math.max(4, h - 2)} rx={3}
                    className={`rc-${r.group} rc-hit${r.is_long ? " rc-long" : ""}`} onClick={() => nav(r.link)}
                    onMouseMove={(e) => t.on(e, `${r.label || l.lane}\n${hhmm(r.start)} · ${mins(r.minutes)}\n${GROUPS.find((g) => g.k === r.group)?.label ?? r.result}${r.is_long ? " · long run" : ""}${r.incident_id ? `\nIncident #${r.incident_id}` : ""}\nClick to open`)} onMouseLeave={t.off} />))}
              </g>);
          })}
        </svg>)}
      {t.el}
    </div>
  );
}

// ── 3. how long each task takes ──────────────────────────────────────────────────────────────────
export function Durations({ rows }: { rows: DurTask[] }) {
  const nav = useNavigate();
  const t = useTip();
  const [ref, W0] = useWidth();
  const max = Math.max(1, ...rows.map((r) => r.max));
  const W = W0, ROW = 28, L = 190, top = 18;
  const H = top + rows.length * ROW + 4;
  const x = (m: number) => L + ((W - L - 12) * m) / max;
  const ticks = Array.from({ length: 5 }, (_, i) => (max * i) / 4);
  return (
    <div className="rc-plot" ref={ref}>
      {!rows.length ? <p className="muted">No finished runs in this period.</p> : <>
      <svg viewBox={`0 0 ${W} ${H}`} className="rc-svg" role="img" aria-label="Run duration per task">
        {ticks.map((m) => <g key={m}><line x1={x(m)} x2={x(m)} y1={top - 4} y2={H} className="rc-grid" /><text x={x(m)} y={11} className="rc-axis" textAnchor="middle">{mins(m)}</text></g>)}
        {rows.map((r, i) => {
          const cy = top + i * ROW + ROW / 2;
          return (
            <g key={r.task}>
              <text x={L - 8} y={cy + 4} className="rc-lane" textAnchor="end">{r.task.length > 28 ? `${r.task.slice(0, 27)}…` : r.task}</text>
              {r.points.map((p, j) => (
                <circle key={p.id} cx={x(p.m)} cy={cy + ((j % 5) - 2) * 2} r={4} className={`rc-dot rc-hit${p.slow ? " rc-slow" : ""}`} onClick={() => nav(p.link)}
                  onMouseMove={(e) => t.on(e, `${r.task}\n${mins(p.m)}${p.slow ? " – among the slowest 10 %" : ""}\nUsual: ${mins(r.median)}\nClick to open`)} onMouseLeave={t.off} />))}
              <line x1={x(r.median)} x2={x(r.median)} y1={cy - 9} y2={cy + 9} className="rc-median"
                onMouseMove={(e) => t.on(e, `${r.task}\nUsual (median): ${mins(r.median)}\nSlowest 10 % from: ${mins(r.p90)}\nLongest: ${mins(r.max)}\n${r.runs} finished runs`)} onMouseLeave={t.off} />
            </g>);
        })}
      </svg>
      <p className="rc-legend small"><span><i className="rc-sw rc-dotkey" />one finished run</span><span><i className="rc-sw rc-slowkey" />among the slowest 10 %</span><span><i className="rc-sw rc-medkey" />usual time (median)</span></p></>}
      {t.el}
    </div>
  );
}

// ── 4. weekday × hour ────────────────────────────────────────────────────────────────────────────
export function WeekGrid({ grid, onCell }: { grid: Cell[][]; onCell: (weekday: number, hour: number) => void }) {
  const t = useTip();
  const [what, setWhat] = useState<"runs" | "bad">("runs");
  const max = Math.max(1, ...grid.flat().map((c) => c[what]));
  const [ref, W0] = useWidth();
  const W = W0, L = 40, top = 16, C = (W - L) / 24, R = 22;
  const H = top + 7 * R + 2;
  const level = (v: number) => (v === 0 ? 0 : Math.min(5, 1 + Math.floor((4 * v) / max)));
  return (
    <div className="rc-plot" ref={ref}>
      <div className="row rc-daypick">
        <Select size="small" value={what} onChange={(_, d) => setWhat(d.value as "runs" | "bad")} aria-label="Show">
          <option value="runs">All runs</option><option value="bad">Failed or stopped only</option>
        </Select>
        <span className="muted small">Darker = more. Click a cell to list its runs.</span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="rc-svg" role="img" aria-label="Runs by weekday and hour">
        {Array.from({ length: 24 }, (_, h) => h % 3 === 0 && <text key={h} x={L + h * C + C / 2} y={11} className="rc-axis" textAnchor="middle">{String(h).padStart(2, "0")}</text>)}
        {grid.map((row, d) => (
          <g key={d}>
            <text x={L - 6} y={top + d * R + R / 2 + 4} className="rc-lane" textAnchor="end">{WEEK[d]}</text>
            {row.map((c, h) => (
              <rect key={h} x={L + h * C + 1} y={top + d * R + 1} width={C - 2} height={R - 2} rx={3}
                className={`rc-heat ${what === "bad" ? "rc-heat-bad" : ""} rc-h${level(c[what])}${c.runs ? " rc-hit" : ""}`}
                onClick={() => c.runs && onCell(d, h)}
                onMouseMove={(e) => t.on(e, `${WEEK[d]} ${String(h).padStart(2, "0")}:00–${String(h).padStart(2, "0")}:59\n${c.runs} run${c.runs === 1 ? "" : "s"}, ${c.bad} failed or stopped`)} onMouseLeave={t.off} />))}
          </g>))}
      </svg>
      <p className="rc-legend small"><span>Fewer</span>{[1, 2, 3, 4, 5].map((l) => <i key={l} className={`rc-sw rc-heat ${what === "bad" ? "rc-heat-bad" : ""} rc-h${l}`} />)}<span>More (max {max})</span></p>
      {t.el}
    </div>
  );
}

// ── 5. where it fails ────────────────────────────────────────────────────────────────────────────
export function WhereItFails({ rows, onTask }: { rows: Failing[]; onTask: (task: string) => void }) {
  const t = useTip();
  const shown = useMemo(() => rows.filter((r) => r.runs), [rows]);
  const [ref, W0] = useWidth();
  const W = W0, ROW = 26, L = 220, top = 4;
  const H = top + shown.length * ROW;
  const x = (p: number) => ((W - L - 110) * p) / 100;
  return (
    <div className="rc-plot" ref={ref}>
      {!shown.length ? <p className="muted">No ended runs in this period.</p> :
      <svg viewBox={`0 0 ${W} ${H}`} className="rc-svg" role="img" aria-label="Failure rate per task">
        {shown.map((r, i) => {
          const cy = top + i * ROW;
          return (
            <g key={r.task} className="rc-hit" onClick={() => onTask(r.task)} onMouseMove={(e) => t.on(e, `${r.task}\n${r.failed} of ${r.runs} runs failed or stopped (${r.rate} %)\nClick to list them`)} onMouseLeave={t.off}>
              <text x={L - 8} y={cy + 17} className="rc-lane" textAnchor="end">{r.task.length > 30 ? `${r.task.slice(0, 29)}…` : r.task}</text>
              <rect x={L} y={cy + 6} width={W - L - 110} height={14} rx={4} className="rc-track" />
              {r.rate > 0 && <rect x={L} y={cy + 6} width={Math.max(4, x(r.rate))} height={14} rx={4} className="rc-bad" />}
              <text x={L + x(r.rate) + 8} y={cy + 17} className="rc-val">{r.rate} % · {r.failed} of {r.runs}</text>
            </g>);
        })}
      </svg>}
      {t.el}
    </div>
  );
}
