import type { Category } from "../api/client";

export const CATEGORY: Record<Category, { label: string; color: "danger" | "warning" | "success" | "informative" | "important" | "subtle" }> = {
  EXTERNAL_DEPENDENCY: { label: "System / API down", color: "warning" },
  ENVIRONMENT: { label: "User's PC", color: "success" },
  ACCESS: { label: "Access", color: "success" },
  DATA: { label: "Input data", color: "success" },
  BOT_DEFECT: { label: "Bot defect", color: "danger" },
  UNKNOWN: { label: "Unknown", color: "subtle" },
};

export const SOURCE: Record<string, string> = {
  dependency: "Outage", verified: "Verified answer", rule: "Rule", history: "Past ticket", ai: "AI (not verified)",
  none: "No answer",
};

export const RERUN: Record<string, string> = {
  auto: "Automatic", on_recovery: "When system is back", offer: "Offered to user", after_user_fix: "After user fix",
  none: "No",
};

export const STATE: Record<string, { label: string; color: "danger" | "warning" | "success" | "informative" | "important" | "subtle" }> = {
  DIAGNOSED: { label: "Answer sent", color: "informative" },
  RESOLVED: { label: "Fixed – rerun succeeded", color: "success" },
  FIX_FAILED: { label: "Advice did not fix it", color: "danger" },
  TICKET_REQUESTED: { label: "Ticket requested", color: "warning" },
  TICKET_RAISED: { label: "Ticket raised", color: "important" },
  TICKET_RESOLVED: { label: "Ticket resolved – waiting for rerun", color: "success" },
  CLOSED: { label: "Closed", color: "subtle" },
};

export const NOTE_STATUS: Record<string, { label: string; color: "danger" | "warning" | "success" | "informative" | "important" | "subtle" }> = {
  queued: { label: "Queued", color: "informative" },
  sent: { label: "Sent", color: "success" },
  logged: { label: "Logged only", color: "subtle" },
  skipped: { label: "No recipient", color: "warning" },
  suppressed: { label: "Allow-list blocked", color: "warning" },
  failed: { label: "Failed", color: "danger" },
};

export const NOTE_KIND: Record<string, string> = {
  ticket_raised: "Ticket raised → user",
  ticket_l2: "New ticket → Prod Support",
  ticket_assigned: "Ticket picked up → user",
  ticket_resolved: "Ticket resolved → user",
  unattended_result: "Unattended failure → user",
  unattended_l2: "Unattended failure → Prod Support",
  outage_opened: "Outage → Prod Support + owner",
  outage_recovered: "Recovered → affected user",
  outage_recovered_l2: "Recovered → Prod Support + owner",
  test: "Test email",
};
