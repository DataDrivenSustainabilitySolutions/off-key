import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { HistoryPreference } from "@/types/telemetry-history";
import { intervalLabel } from "./history-presentation";

export function HistoryViewControls({ value, onChange, intervalMs }: {
  value: HistoryPreference; onChange: (value: HistoryPreference) => void; intervalMs?: number;
}) {
  const automatic = value.mode === "auto";
  return <Tooltip><TooltipTrigger asChild>
    <button type="button" className="ex-history-view" aria-label="Automatic averaging" aria-pressed={automatic}
      onClick={() => onChange({ mode: automatic ? "raw" : "auto" })}>
      {automatic ? "Averaged" : "Raw"}
    </button>
  </TooltipTrigger><TooltipContent sideOffset={6}>
    <span className="block">{automatic ? "Show raw readings" : "Use automatic averaging"}</span>
    {automatic && !!intervalMs && <span className="block opacity-70">{intervalLabel(intervalMs)} mean · min–max</span>}
  </TooltipContent></Tooltip>;
}
