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
