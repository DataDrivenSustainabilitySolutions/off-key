import { useCallback, useState } from "react";
import { usePollingLoop } from "@/hooks/use-polling";
import { apiUtils } from "@/lib/api-client";
import { API_CONFIG } from "@/lib/api-config";
import { getErrorMessage } from "@/lib/errors";
import type { ActiveService } from "@/types/monitoring";

/** Stopped or deleted monitors whose results and alarms are kept until someone erases them. */
export function useEndedMonitors(enabled: boolean) {
  const [ended, setEnded] = useState<ActiveService[]>([]);
  const [error, setError] = useState("");
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const rows = await apiUtils.get<ActiveService[]>(API_CONFIG.ENDPOINTS.MONITORING.ENDED, { signal });
      if (!signal.aborted) { setEnded(rows); setError(""); }
    } catch (reason) {
      if (!signal.aborted) setError(`Ended monitors could not be loaded. ${getErrorMessage(reason)}`);
    }
  }, []);
  const { reload } = usePollingLoop(load, { enabled, intervalMs: 60_000, pauseWhenHidden: true, resumeOnVisible: true });
  return { ended, error, reload };
}
