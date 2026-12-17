import { useState } from "react";
import { Check, CircleAlert, LoaderCircle, Minus } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatTimeOfDay } from "@/lib/format-time";
import { checkTone, outcomes, type BrokerCheck } from "./useBrokerChecks";

/** The outcome and time of a finished check, with its reason when the problem does not already say it. */
function checkSummary(check: BrokerCheck, problem?: string) {
  const status = check.result?.status;
  const reason = check.result?.message ?? check.error;
  return [status ? outcomes[status] : "Check failed", reason !== problem ? reason : undefined,
    check.result && `Checked at ${formatTimeOfDay(check.result.checked_at)}`].filter(Boolean).join(" · ");
}

/**
 * Compact status or check indicator for a broker row. Hovering, focusing, or tapping
 * reveals the full connection detail in a tooltip so rows stay a single line.
 */
export function BrokerCheckMark({
  check,
  problem,
  label: shortLabel,
  tone = "danger",
}: {
  check?: BrokerCheck;
  problem?: string;
  label?: string;
  tone?: "positive" | "warning" | "danger" | "neutral";
}) {
  const [open, setOpen] = useState(false);
  if (check?.pending) {
    return <LoaderCircle size={14} className="source-check-mark animate-spin" role="img" aria-label="Checking connection" />;
  }
  if (!problem && !check) return null;
  const status = check?.result?.status;
  const summary = check ? checkSummary(check, problem) : undefined;
  const details = [problem, summary].filter(Boolean).join(" · ");
  const Icon = problem ? CircleAlert : status === "reachable" ? Check : Minus;
  const markTone = problem ? tone : checkTone(check);
  const triggerLabel = shortLabel ? `${shortLabel}: ${details}` : details;

  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger asChild onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        setOpen(current => !current);
      }}>
        <button
          type="button"
          className={`source-check-trigger source-check-mark--${markTone}`}
          aria-label={triggerLabel}
        >
          <Icon size={14} strokeWidth={2.2} aria-hidden="true" />
          {shortLabel && <span>{shortLabel}</span>}
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" sideOffset={6} className="max-w-[min(22rem,calc(100vw-2rem))] text-left leading-5 text-pretty">
        {problem && <p className="font-medium">{problem}</p>}
        {summary && <p className={problem ? "mt-1 opacity-80" : undefined}>{summary}</p>}
      </TooltipContent>
    </Tooltip>
  );
}
