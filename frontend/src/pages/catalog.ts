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
  dependency: "System outage", verified: "Approved answer", rule: "Known-error rule", history: "KB", kb: "KB",
  ai: "AI (not verified)", ai_reuse: "AI, reused (no cost)", none: "No answer", known_issue: "Known issue (L2)",
};

export const RERUN: Record<string, string> = {
  auto: "Automatic", on_recovery: "When system is back", offer: "Offered to user", after_user_fix: "After user fix",
  none: "No",
};

export const STATE: Record<string, { label: string; color: "danger" | "warning" | "success" | "informative" | "important" | "subtle" }> = {
  DIAGNOSED: { label: "Answer sent – L2 to check", color: "informative" },
  AWAITING_RERUN: { label: "Waiting for rerun", color: "informative" },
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
  preview: { label: "Preview only", color: "informative" },
  suppressed: { label: "Blocked (old allow-list)", color: "subtle" },
  failed: { label: "Failed", color: "danger" },
};

export const NOTE_KIND: Record<string, string> = {
  ticket_raised: "Ticket raised → user",
  ticket_l2: "New ticket → Prod Support",
  ticket_assigned: "Ticket picked up → user",
  ticket_resolved: "Ticket resolved → user",
  ticket_resolved_l2: "Ticket resolved → Prod Support",
  known_issue_user: "Known issue → user",
  known_issue_resolved: "Known issue fixed → user",
  known_issue_resolved_l2: "Known issue fixed → Prod Support",
  known_issue_not_fixed: "Closed, not fixed → Prod Support",
  known_issue_regression: "Regression → Prod Support",
  ki_testing: "Fix in testing – please rerun → user",
  ki_testing_l2: "Fix in testing → Prod Support",
  ki_testing_reminder: "Rerun reminder → user",
  ki_testing_failed_user: "Still not fixed → user",
  ki_testing_failed: "Failed in testing → Prod Support",
  ki_testing_passed: "All reruns passed → Prod Support",
  known_issue_reruns_ok: "Known issue: all reruns OK → Prod Support",
  incident_rerun_ok: "Incident: rerun OK after the L1 resolution → Prod Support",
  known_issue_reruns_reverted: "Known issue: failed again before closing → Prod Support",
  ki_testing_overdue: "Users not rerun → Prod Support",
  unattended_result: "Unattended failure → user",
  unattended_l2: "Unattended failure → Prod Support",
  outage_opened: "Outage → Prod Support + owner",
  outage_recovered: "Recovered → affected user",
  outage_recovered_l2: "Recovered → Prod Support + owner",
  test: "Test email",
};

/** What the incident is waiting for, in one sentence. */
export const NEXT_STEP: Record<string, string> = {
  DIAGNOSED: "The user has the answer. L2: check it below – one click records your decision.",
  AWAITING_RERUN: "Waiting for the user to rerun this task (up to 2 days). A successful rerun resolves it; a failed one brings it back to Needs review.",
  RESOLVED: "Done – the rerun succeeded, so the advice worked.",
  FIX_FAILED: "The rerun failed with the same error. L2: correct the answer or raise a ticket.",
  TICKET_REQUESTED: "The user asked for a ticket. L2: raise it in Jira (Follow-up below).",
  TICKET_RAISED: "A Jira ticket is open. The user is emailed when it is picked up and when it is resolved.",
  TICKET_RESOLVED: "The ticket is resolved – waiting for the user's rerun to confirm the fix.",
  CLOSED: "Closed.",
};

/** Where the incident sits on Detected → Diagnosed → L2 decision → Rerun → Resolved (index of the current step). */
export function stepOf(state: string, reviewed: boolean): number {
  if (state === "RESOLVED") return 4;
  if (state === "AWAITING_RERUN" || state === "TICKET_RESOLVED") return 3;
  if (state === "CLOSED") return 4;
  if (reviewed || state.startsWith("TICKET")) return 2;
  return 1;
}

export const TERMS = {
  signature: "A fingerprint of the error (exception type + cleaned-up message). Runs with the same signature get the same approved answer.",
  write_step: "The bot had started creating or changing records (e.g. in ICON). A rerun could create duplicates, so it is never automatic.",
  known_issue: "Several runs with the same root cause, grouped under one Jira ticket.",
  approved: "Approved by L2: future runs with the same error get this answer instantly, with no AI cost.",
  proven: "Proven = a user's rerun succeeded after following this answer. Switched off automatically after 3 failed reruns.",
  shadow: "Shadow mode: the AI works on every failure, but users are not shown anything yet.",
};

/** Colour of the "Answered by" badge: trusted (green), KB (blue), AI (amber), nothing (red). */
export function answeredColor(label: string): "success" | "brand" | "warning" | "danger" | "informative" {
  if (label.startsWith("KB")) return "brand";
  if (label.startsWith("AI")) return "warning";
  if (label === "No answer") return "danger";
  if (label.startsWith("System outage")) return "informative";
  return "success";
}

/** Five plain stages used everywhere (lists, incident page, Command Centre). The exact state stays in the tooltip. */
export type Stage = "new" | "needs_l2" | "with_user" | "with_ticket" | "closed";
export const STAGES: { id: Stage; label: string; help: string }[] = [
  { id: "new", label: "New", help: "The L1 resolution was sent; L2 has not checked it yet." },
  { id: "needs_l2", label: "Needs L2", help: "A person must decide: the rerun failed, or the user asked for a ticket." },
  { id: "with_user", label: "With user", help: "Waiting for the user's rerun after the L1 resolution or a fix." },
  { id: "with_ticket", label: "With L2 ticket", help: "A Jira ticket is open; L2 is working on it." },
  { id: "closed", label: "Closed", help: "Fixed, or closed by L2 or automatically." },
];
export function stageOf(state: string, reviewed = false, kiJira = ""): Stage {
  if (state === "RESOLVED" || state === "CLOSED") return "closed";
  if (state === "FIX_FAILED" || state === "TICKET_REQUESTED") return "needs_l2";
  if (state === "TICKET_RAISED") return "with_ticket";
  if (state === "AWAITING_RERUN" || state === "TICKET_RESOLVED") return "with_user";
  if (kiJira) return "with_ticket";
  return reviewed ? "with_user" : "new";
}
export const STAGE_LABEL: Record<Stage, string> = Object.fromEntries(STAGES.map((s) => [s.id, s.label])) as Record<Stage, string>;
