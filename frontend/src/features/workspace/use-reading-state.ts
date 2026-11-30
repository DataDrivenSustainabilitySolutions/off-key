import { useMemo } from "react";
import { useNow } from "@/hooks/use-now";
import type { ExplorerNode } from "@/domain/system/navigationIndex";
import { isReadingLeaf } from "@/domain/system/readingActivity";
import { readingState, readingWatchers } from "@/domain/system/sourceState";
import { useMonitoringServices } from "@/domain/monitoring/useMonitoringServices";
import type { SourceState } from "@/types/source-state";
import { useCatalogue } from "./catalogue-context";
import { useLiveStatus } from "./use-live-status";

/** The circle of the selected reading, as its catalogue row shows it; nothing for anything else. */
export function useReadingState(node: ExplorerNode | undefined): SourceState | undefined {
  const { system, telemetry, previewStreamIds } = useCatalogue();
  const reading = !!node && isReadingLeaf(node);
  const { services } = useMonitoringServices(reading);
  const watchers = useMemo(() => readingWatchers(services), [services]);
  const liveStatus = useLiveStatus(telemetry, reading);
  const now = useNow(1000, reading);
  const runtime = system.snapshot?.runtime;
  return reading ? readingState(node, { telemetry, liveStreamIds: previewStreamIds, runtime }, liveStatus, now, watchers) : undefined;
}
