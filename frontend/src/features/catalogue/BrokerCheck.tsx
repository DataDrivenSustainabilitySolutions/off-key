import { useState } from "react";
import { LoaderCircle } from "lucide-react";
import { SourceDot } from "@/components/source-state/SourceDot";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatTimeOfDay } from "@/lib/format-time";
import type { SourceState } from "@/types/source-state";
import { outcomes, type BrokerCheck } from "./useBrokerChecks";

/** The outcome and time of a finished check, with its reason when the problem does not already say it. */
function checkSummary(check: BrokerCheck, problem?: string) {
  const status = check.result?.status;
  const reason = check.result?.message ?? check.error;
  return [status ? outcomes[status] : "Check failed", reason !== problem ? reason : undefined,
    check.result && `Checked at ${formatTimeOfDay(check.result.checked_at)}`].filter(Boolean).join(" · ");
}

/**
 * Leading status circle for every broker row: green when recording (or hollow green when a check
 * confirmed reachability), red on errors, amber when reconnecting or timed out, and gray when idle.
 * Hovering, focusing, or tapping reveals the full status and any connection error in a tooltip.
 */
export function BrokerCheckMark({
  statusLabel,
  statusTone,
  check,
  problem,
  problemTone = "danger",
}: {
  statusLabel: string;
  statusTone: "positive" | "warning" | "danger" | "neutral";
  check?: BrokerCheck;
  problem?: string;
  problemTone?: "warning" | "danger";
}) {
  const [open, setOpen] = useState(false);
  if (check?.pending) {
    return <span className="source-check-slot"><LoaderCircle size={13} className="source-check-mark animate-spin" role="img" aria-label="Checking connection" /></span>;
  }

  const checkResult = check?.result?.status;
  const summary = check ? checkSummary(check, problem) : undefined;
  const dot: Pick<SourceState, "tone" | "filled"> = problem
    ? { tone: problemTone === "warning" ? "problem" : "anomaly", filled: true }
    : statusTone === "danger" ? { tone: "anomaly", filled: true }
    : statusTone === "positive" ? { tone: "live", filled: true }
    : statusTone === "warning" ? { tone: "problem", filled: false }
    : checkResult === "reachable" ? { tone: "live", filled: false }
    : { tone: "off", filled: false };

  const details = [problem, summary].filter(Boolean).join(" · ");
  const triggerLabel = problem
    ? `${statusLabel}: ${details}`
    : summary ? `${statusLabel} · ${summary}` : statusLabel;

  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger asChild onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        setOpen(current => !current);
      }}>
        <button type="button" className="source-check-trigger" aria-label={triggerLabel}>
          <SourceDot tone={dot.tone} filled={dot.filled} label="" />
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" align="start" sideOffset={6} collisionPadding={12} className="max-w-[min(22rem,calc(100vw-2rem))] text-left leading-5 text-pretty">
        <p className="font-medium">{problem ?? statusLabel}</p>
        {summary && <p className="mt-1 opacity-80">{summary}</p>}
      </TooltipContent>
    </Tooltip>
  );
}
