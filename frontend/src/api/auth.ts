import { QueryClient, useQuery } from "@tanstack/react-query";
import { api, Me, Role } from "./client";

const RANK: Record<Role, number> = { viewer: 0, admin: 1, manager: 2 };

export const atLeast = (role: Role | undefined, min: Role) => !!role && RANK[role] >= RANK[min];

export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api.get<Me>("/auth/me"), retry: false, staleTime: 60_000 });
}

/** True when the signed-in user has at least this role (the server enforces the same rules). */
export function useCan(min: Role): boolean {
  return atLeast(useMe().data?.role, min);
}

export const ROLE_LABEL: Record<Role, string> = {
  viewer: "Viewer", admin: "Admin – L2 / bot team", manager: "Manager",
};

/** After login / logout: drop every cached page and ask the server who is signed in now. */
export function resetSession(qc: QueryClient) {
  qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
  return qc.invalidateQueries({ queryKey: ["me"] });
}
