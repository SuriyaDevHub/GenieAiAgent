import { Button, Tooltip } from "@fluentui/react-components";
import { ArrowDownload16Regular, ArrowDownload20Regular } from "@fluentui/react-icons";
import { useState } from "react";
import { downloadIncidentLog } from "../api/client";

/** "Download log" for L2 / managers: the original bot log, fetched from storage, every download audited. */
export default function LogDownload({ incidentId, compact = false }: { incidentId: number; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const go = async () => {
    setBusy(true); setErr("");
    try { await downloadIncidentLog(incidentId); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  };
  const tip = "Download the original bot log (contains personal data – internal use only; the download is recorded in the audit log)";
  return (
    <span className="log-dl">
      {compact
        ? <Tooltip content={tip} relationship="label"><Button size="small" appearance="subtle" icon={<ArrowDownload16Regular />} disabled={busy} onClick={go} /></Tooltip>
        : <Tooltip content={tip} relationship="description"><Button size="small" icon={<ArrowDownload20Regular />} disabled={busy} onClick={go}>{busy ? "Downloading…" : "Download log"}</Button></Tooltip>}
      {err && <span className="error small" role="alert"> {err}</span>}
    </span>
  );
}
