import { STAGE_LABEL, STAGES, STATE, stageOf } from "./catalog";

/** "With user" with the exact state ("Waiting for rerun") in the tooltip and, when asked, as small text. */
export function StageBadge({ state, reviewed, kiJira, detail }: { state: string; reviewed?: boolean; kiJira?: string; detail?: boolean }) {
  const s = stageOf(state, !!reviewed, kiJira ?? "");
  const exact = STATE[state]?.label ?? state;
  const help = STAGES.find((x) => x.id === s)?.help ?? "";
  return (
    <span className={`stage s-${s}`} title={`${STAGE_LABEL[s]}: ${help}\nExact state: ${exact}`}>
      {STAGE_LABEL[s]}{detail && <small> · {exact}</small>}
    </span>
  );
}
