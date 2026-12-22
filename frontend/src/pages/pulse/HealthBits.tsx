import { fmtTime } from "../../time";
import { HEALTH_LABEL, HealthStatus } from "../../api/pulse";

/** Status = colour + icon + word, never colour alone. */
export function StatusTag({ s }: { s: HealthStatus | string }) {
  const h = HEALTH_LABEL[s] ?? HEALTH_LABEL.unknown;
  return <span className={`stag ${s}`}><span aria-hidden>{h.icon}</span>{h.label}</span>;
}

/** Last checks as small squares (oldest left); hover shows time and status. */
export function HistoryStrip({ items }: { items: { at: string; status: string }[] }) {
  if (!items.length) return <span className="muted">–</span>;
  return (
    <span className="hstrip" aria-label={`${items.filter((i) => i.status === "ok").length} of ${items.length} checks healthy`}>
      {items.slice(-24).map((i) => <span key={i.at} className={`hsq ${i.status}`} title={`${fmtTime(i.at)} – ${HEALTH_LABEL[i.status]?.label ?? i.status}`} />)}
    </span>
  );
}
