import { createContext, ReactNode, useContext, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

/** Time zone switch (top bar, next to the theme). The server sends every time in UTC; the console shows it in the
 *  zone picked here. Auto = this PC's zone. Kept in this browser only, like the theme. */
export const ZONES: [string, string][] = [
  ["auto", "Auto (this PC)"],
  ["Asia/Kolkata", "India (IST)"],
  ["Europe/London", "UK (London)"],
  ["America/New_York", "US Eastern (New York)"],
  ["America/Chicago", "US Central (Chicago)"],
  ["Asia/Hong_Kong", "Hong Kong"],
  ["Asia/Singapore", "Singapore"],
  ["UTC", "UTC"],
];
const KEY = "genie-tz";
const SHORT: Record<string, string> = { "Asia/Kolkata": "IST", "Asia/Calcutta": "IST", "Asia/Hong_Kong": "HKT", "Asia/Singapore": "SGT", UTC: "UTC", "Etc/UTC": "UTC" };

const pcZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; } };
const read = () => { try { const v = localStorage.getItem(KEY); return v && ZONES.some(([z]) => z === v) ? v : "auto"; } catch { return "auto"; } };

let choice = read();
/** The IANA zone everything is shown in right now. */
export const activeZone = () => (choice === "auto" ? pcZone() : choice);

/** Server times: ISO in UTC. Old values without a zone are UTC too (never this PC's time). */
export function toDate(v: string | number | Date | null | undefined): Date | null {
  if (v == null || v === "") return null;
  if (v instanceof Date) return v;
  if (typeof v === "number") return new Date(v);
  const s = /T\d|\s\d{1,2}:\d{2}/.test(v) && !/(Z|[+-]\d{2}:?\d{2})$/i.test(v.trim()) ? v.trim().replace(" ", "T") + "Z" : v;
  const d = new Date(s);
  return isNaN(d.getTime()) ? null : d;
}

/** IST / BST / EST … for a zone at a moment. */
export function zoneAbbr(d: Date, zone = activeZone()): string {
  if (SHORT[zone]) return SHORT[zone];
  for (const loc of ["en-GB", "en-US"]) {
    const p = new Intl.DateTimeFormat(loc, { timeZone: zone, timeZoneName: "short" }).formatToParts(d).find((x) => x.type === "timeZoneName")?.value;
    if (p && !/^GMT[+-]/.test(p)) return p;
  }
  return new Intl.DateTimeFormat("en-GB", { timeZone: zone, timeZoneName: "shortOffset" }).formatToParts(d).find((x) => x.type === "timeZoneName")?.value ?? zone;
}

const parts = (d: Date, zone: string, o: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-GB", { timeZone: zone, ...o }).format(d);

/** "22 Dec 15:05 IST" (year added when not this year). */
export function fmt(v: string | number | Date | null | undefined, o: { zone?: boolean; seconds?: boolean } = {}): string {
  const d = toDate(v);
  if (!d) return "–";
  const z = activeZone();
  const sameYear = parts(d, z, { year: "numeric" }) === parts(new Date(), z, { year: "numeric" });
  const s = parts(d, z, { day: "numeric", month: "short", ...(sameYear ? {} : { year: "numeric" }), hour: "2-digit", minute: "2-digit",
    ...(o.seconds ? { second: "2-digit" } : {}), hourCycle: "h23" });
  return o.zone === false ? s.replace(",", "") : `${s.replace(",", "")} ${zoneAbbr(d, z)}`;
}
/** "15:05" now in a zone (this PC's zone when none is given). */
export function clockIn(zone?: string): string {
  return new Intl.DateTimeFormat("en-GB", { timeZone: zone ?? pcZone(), hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date());
}
/** "22 Dec 2026". */
export function fmtDate(v: string | number | Date | null | undefined): string {
  const d = toDate(v);
  return d ? parts(d, activeZone(), { day: "numeric", month: "short", year: "numeric" }) : "–";
}
/** "15:05:09". */
export function fmtTime(v: string | number | Date | null | undefined): string {
  const d = toDate(v);
  return d ? parts(d, activeZone(), { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }) : "–";
}
/** A calendar day sent by the server ("2026-12-22", already counted in this zone): shown as is, never shifted. */
export function fmtDay(day: string, o: Intl.DateTimeFormatOptions = { day: "numeric", month: "short" }): string {
  const d = new Date(`${day.slice(0, 10)}T12:00:00Z`);
  return isNaN(d.getTime()) ? day : new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", ...o }).format(d);
}
/** "5 min ago", "3 h ago", "2 d ago"; "in 3 h" for the future. Same in every zone. */
export function ago(v: string | number | Date | null | undefined): string {
  const d = toDate(v);
  if (!d) return "–";
  const m = Math.round((Date.now() - d.getTime()) / 60000);
  const a = Math.abs(m);
  const t = a < 1 ? "just now" : a < 60 ? `${a} min` : a < 1440 ? `${Math.round(a / 60)} h` : `${Math.round(a / 1440)} d`;
  return a < 1 ? t : m >= 0 ? `${t} ago` : `in ${t}`;
}
/** Hover text: the same moment in UTC and the team's other zones. */
export function zonesTitle(v: string | number | Date | null | undefined): string {
  const d = toDate(v);
  if (!d) return "";
  const show = ["Asia/Kolkata", "Europe/London", "America/New_York", "Asia/Hong_Kong", "UTC"];
  return show.map((z) => `${parts(d, z, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).replace(",", "")} ${zoneAbbr(d, z)}`).join("\n");
}
/** The time on the user's own PC, from its offset in minutes east of UTC: "10:35 (UTC+00:00)". */
export function pcTime(v: string | null | undefined, offsetMin: number | null | undefined): string {
  const d = toDate(v);
  if (!d || offsetMin == null) return "";
  const t = new Date(d.getTime() + offsetMin * 60000);
  const sign = offsetMin >= 0 ? "+" : "-";
  const a = Math.abs(offsetMin);
  return `${new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(t).replace(",", "")} (UTC${sign}${String(Math.floor(a / 60)).padStart(2, "0")}:${String(a % 60).padStart(2, "0")})`;
}

/** <When at={iso} /> – the time in the chosen zone; hover shows it in the other zones. */
export function When({ at, agoText, seconds }: { at: string | null | undefined; agoText?: boolean; seconds?: boolean }) {
  useZone();
  if (!at) return <>–</>;
  return <time dateTime={toDate(at)?.toISOString()} title={(agoText ? fmt(at) + "\n\n" : "") + zonesTitle(at)}>{agoText ? ago(at) : fmt(at, { seconds })}</time>;
}

const Ctx = createContext<{ choice: string; zone: string; set: (z: string) => void }>({ choice: "auto", zone: activeZone(), set: () => {} });
export const useZone = () => useContext(Ctx);

export function ZoneRoot({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [c, setC] = useState(choice);
  useEffect(() => { choice = c; }, [c]);
  const set = (z: string) => {
    choice = z;
    setC(z);
    try { if (z === "auto") localStorage.removeItem(KEY); else localStorage.setItem(KEY, z); } catch { /* private window */ }
    qc.invalidateQueries(); // per-day charts are counted on the server in this zone
  };
  // key: every page re-renders its times in the new zone
  return <Ctx.Provider value={{ choice: c, zone: activeZone(), set }}><div key={c} style={{ display: "contents" }}>{children}</div></Ctx.Provider>;
}
