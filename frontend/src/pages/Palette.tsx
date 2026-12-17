import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

export interface PaletteEntry { label: string; to: string; group: string; hint?: string }

/** Ctrl+K: jump to any page, an incident (#123), a known issue (KI-4) or search incidents for any text. */
export function CommandPalette({ entries, open, onClose }: { entries: PaletteEntry[]; open: boolean; onClose: () => void }) {
  const nav = useNavigate();
  const [q, setQ] = useState("");
  const [sel, setSel] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setQ(""); setSel(0); setTimeout(() => input.current?.focus(), 0); } }, [open]);
  const items = useMemo(() => {
    const t = q.trim();
    const out: PaletteEntry[] = [];
    const inc = t.match(/^(?:#|inc-?)?\s*(\d{1,9})$/i);
    if (inc) out.push({ label: `Open incident #${inc[1]}`, to: `/incidents/${inc[1]}`, group: "Go to" });
    const ki = t.match(/^ki-?\s*(\d{1,9})$/i);
    if (ki) out.push({ label: `Open known issue KI-${ki[1]}`, to: `/incidents/known/${ki[1]}`, group: "Go to" });
    const words = t.toLowerCase().split(/\s+/).filter(Boolean);
    out.push(...entries.filter((e) => words.every((w) => `${e.label} ${e.group} ${e.hint ?? ""}`.toLowerCase().includes(w))).slice(0, 12));
    if (t) out.push({ label: `Search incidents for “${t}”`, to: `/incidents?q=${encodeURIComponent(t)}`, group: "Search" });
    return out;
  }, [q, entries]);
  if (!open) return null;
  const go = (e?: PaletteEntry) => { if (!e) return; onClose(); nav(e.to); };
  return (
    <div className="palette-back" onMouseDown={onClose}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Go to" onMouseDown={(e) => e.stopPropagation()}>
        <input ref={input} value={q} placeholder="Type a page, #incident, KI-n, a Jira key or any text…" aria-label="Go to"
          onChange={(e) => { setQ(e.target.value); setSel(0); }}
          onKeyDown={(e) => {
            if (e.key === "Escape") onClose();
            else if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(items.length - 1, s + 1)); }
            else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(0, s - 1)); }
            else if (e.key === "Enter") { e.preventDefault(); go(items[sel]); }
          }} />
        <ul role="listbox">
          {items.map((e, i) => (
            <li key={`${e.to}-${i}`} role="option" aria-selected={i === sel} className={i === sel ? "on" : ""}
              onMouseEnter={() => setSel(i)} onClick={() => go(e)}>
              <span>{e.label}</span><small>{e.group}</small></li>))}
          {items.length === 0 && <li className="muted">Nothing matches.</li>}
        </ul>
        <div className="palette-foot muted small">↑ ↓ to move · Enter to open · Esc to close</div>
      </div>
    </div>
  );
}
