import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { fmtTime } from "../../api/pulse";
import { STATE } from "../catalog";
import { Empty, ErrorBar } from "../common";

interface RerunBoard {
  waiting: { id: number; bot: string; task: string; state: string; category: string; answered_by: string; user_id: string; since: string; hours_waiting: number }[];
  results_30d: Record<string, number>; write_step_blocks: { id: number; bot: string; task: string; last_step: string; at: string }[]; note: string;
}
const RESULT: Record<string, string> = { success: "Rerun succeeded after the advice", failed: "Rerun failed again", clean_run: "Ran cleanly (advice not seen / L2 ticket open)", expired: "No rerun in time" };

/** Reruns (Tickets, SLA & Reruns): who we are waiting for, what reruns showed, and where rerunning is not safe. */
export default function Reruns() {
  const q = useQuery({ queryKey: ["pulse-reruns"], queryFn: () => api.get<RerunBoard>("/pulse/reruns"), refetchInterval: 60000 });
  const r = q.data;
  return (
    <>
      <ErrorBar error={q.error} />
      <div className="pulse-kpis">
        <div className="kpi-tile violet"><span className="l">Waiting for a rerun</span><span className="v">{r?.waiting.length ?? "–"}</span></div>
        {Object.entries(RESULT).map(([k, l]) => <div key={k} className={`kpi-tile ${k === "success" ? "green" : k === "failed" ? "red" : "grey"}`}><span className="l">{l} (30 d)</span><span className="v">{r?.results_30d[k] ?? 0}</span></div>)}
      </div>
      <div className="card">
        <div className="card-head"><h2>Waiting for the user's rerun</h2></div>
        <p className="muted">{r?.note} An incident with no rerun closes itself after 2 days.</p>
        {!r?.waiting.length ? <Empty title="Nobody to wait for">Incidents appear here once the user has been told what to do.</Empty> : (
          <div className="table-scroll"><table className="t">
            <thead><tr><th>Incident</th><th>Bot · task</th><th>Stage</th><th>Answered by</th>{r.waiting.some((w) => w.user_id) && <th>User</th>}<th>Since</th><th className="n">Hours</th></tr></thead>
            <tbody>{r.waiting.map((w) => (
              <tr key={w.id}><td><Link to={`/incidents/${w.id}`}>#{w.id}</Link></td><td>{w.bot}{w.task ? ` · ${w.task}` : ""}</td>
                <td>{STATE[w.state]?.label ?? w.state}</td><td>{w.answered_by}</td>{r.waiting.some((x) => x.user_id) && <td className="mono">{w.user_id}</td>}
                <td>{fmtTime(w.since)}</td><td className={`n ${w.hours_waiting > 48 ? "bad" : ""}`}>{w.hours_waiting}</td></tr>))}</tbody>
          </table></div>)}
      </div>
      <div className="card">
        <div className="card-head"><h2>Rerun not safe – write step reached (30 days)</h2></div>
        <p className="muted">These runs failed after the bot had started creating or saving records, so a blind rerun could create duplicates. Users are told to check first.</p>
        {!r?.write_step_blocks.length ? <Empty title="None" /> : (
          <table className="t"><thead><tr><th>Incident</th><th>Bot · task</th><th>Last step</th><th>When</th></tr></thead>
            <tbody>{r.write_step_blocks.map((w) => (
              <tr key={w.id}><td><Link to={`/incidents/${w.id}`}>#{w.id}</Link></td><td>{w.bot}{w.task ? ` · ${w.task}` : ""}</td>
                <td className="wrap">{w.last_step || "–"}</td><td>{fmtTime(w.at)}</td></tr>))}</tbody></table>)}
      </div>
    </>
  );
}
