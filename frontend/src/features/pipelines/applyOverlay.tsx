import type { BusyState } from "@/components/BusyOverlay";
import type { PipelineActivationView } from "@/types/pipelines.generated";
import { applyFinished, cancelRefused, REPLACEMENT_UNDER_WAY, type usePipelineApply } from "./applySession";

const phases: Record<PipelineActivationView["phase"], string> = {
  requested: "Preparing your monitor", preflighting: "Checking the configuration",
  validated: "Configuration checked", retiring: "Stopping the previous monitor",
  starting: "Starting monitoring", awaiting_heartbeat: "Waiting for the monitor to connect",
  succeeded: "Monitoring started", cancelling: "Cancelling", cancelled: "Setup cancelled", failed: "Monitoring could not start",
};

/** Where each phase stands among the steps a member sees. */
function stepOf(phase: PipelineActivationView["phase"], replacing: boolean) {
  const steps = replacing ? ["Check", "Stop previous", "Start", "Connect"] : ["Check", "Start", "Connect"];
  const at = (step: string) => steps.indexOf(step);
  const current = phase === "requested" || phase === "preflighting" ? 0
    : phase === "validated" ? 1
      : phase === "retiring" ? at("Stop previous")
        : phase === "starting" ? at("Start")
          : phase === "awaiting_heartbeat" ? at("Connect")
            : undefined;
  return { labels: steps, current };
}

/**
 * The state of a monitoring start, as the overlay over the area being started shows it. Nothing to
 * show when no start is requested: a refused request leaves the setup open, with its reason beside it.
 */
export function applyBusyState({ operation, operationId, request, error, busy, session }: ReturnType<typeof usePipelineApply>,
  { onInspect, onReset }: { onInspect?: (nodeId: string) => void; onReset?: () => void } = {}): BusyState | undefined {
  if (!request && !operationId) return undefined;
  const terminal = applyFinished(operation);
  const failed = operation?.phase === "failed" || !!error;
  const reset = onReset ?? session.reset;
  const back = <button type="button" onClick={reset}>Back to setup</button>;
  if (!operation) {
    if (busy || operationId && !error) return { label: operationId ? "Loading monitoring setup" : "Preparing your monitor" };
    if (request) return {
      label: "Connection interrupted", tone: "error",
      detail: `${error ? `${error} ` : ""}Retry the same request to safely recover its result.`,
      actions: <button type="button" onClick={() => void session.submit()}>Recover start request</button>,
    };
    return { label: "Monitoring setup could not be read", tone: "error", detail: error, actions: back };
  }
  const replacing = !!(request?.replace_monitor_id || operation.predecessor_monitor_id);
  const { labels, current } = stepOf(operation.phase, replacing);
  const issues = operation.issues ?? [];
  const notes = [operation.error ?? error,
    cancelRefused(operation) ? REPLACEMENT_UNDER_WAY : "",
    replacing && operation.phase === "failed" ? "The previous monitor may have stopped. Check its status before trying again." : ""]
    .filter(Boolean).join(" ");
  return {
    label: phases[operation.phase],
    tone: failed ? "error" : operation.phase === "succeeded" ? "done" : operation.phase === "cancelled" ? "stopped" : undefined,
    detail: notes || (current === undefined ? undefined : `Step ${current + 1} of ${labels.length}`),
    steps: terminal || current === undefined ? undefined : { labels, current },
    body: issues.length > 0 && <ul>{issues.map((issue, index) => <li key={index}>
      {issue.node_id && onInspect
        ? <button type="button" onClick={() => { reset(); onInspect(issue.node_id!); }}>{issue.message}</button>
        : issue.message}
    </li>)}</ul>,
    actions: terminal
      ? operation.phase !== "succeeded" && back
      : !cancelRefused(operation) && <button type="button" className="busy-overlay-quiet"
        disabled={busy || operation.phase === "cancelling"} onClick={() => void session.cancel()}>Cancel</button>,
  };
}
