import { useQuery } from "@tanstack/react-query";
import { api, Job } from "./client";

/** Polls a background job until it finishes. */
export function useJob(jobId: number | null) {
  return useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api.get<Job>(`/jobs/${jobId}`),
    enabled: jobId != null,
    refetchInterval: (q) => (q.state.data && ["succeeded", "failed"].includes(q.state.data.status) ? false : 700),
  });
}
