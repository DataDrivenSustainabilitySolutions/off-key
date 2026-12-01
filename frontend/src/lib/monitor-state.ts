import type { ActiveService } from "@/types/monitoring";

/** The phase a monitor is in, in the words and tones every page uses for it. */
export type ServiceState = { label: string; tone: "neutral" | "positive" | "warning" | "danger"; category: "monitoring" | "preparing" | "stopped" | "attention" | "ended" };
export function serviceState(service: ActiveService): ServiceState {
  const stage = service.operational_status.stage;
  if (service.ended_at) return { label: "Ended", tone: "neutral", category: "ended" };
  if (!service.active || stage === "stopped") return { label: "Stopped", tone: "neutral", category: "stopped" };
  if (stage === "failed") return { label: "Failed", tone: "danger", category: "attention" };
  if (service.operational_status.is_stale) return { label: "No recent status", tone: "warning", category: "attention" };
  if (service.operational_status.activity?.inputs_stalled) return { label: "No recent inputs", tone: "warning", category: "attention" };
  if (service.operational_status.activity?.inference_stalled) return { label: "No recent evaluations", tone: "warning", category: "attention" };
  if (service.operational_status.activity?.persistence_stalled) return { label: "Persistence delayed", tone: "warning", category: "attention" };
  if (service.operational_status.coverage?.has_gaps) return { label: "Coverage gap", tone: "warning", category: "attention" };
  if (stage === "degraded") return { label: "Degraded", tone: "warning", category: "attention" };
  // A shadow service records the alarms it would raise and raises none, so it does not read as watching.
  if (stage === "operational") return service.shadow ? { label: "Shadow", tone: "neutral", category: "monitoring" }
    : { label: "Watching", tone: "positive", category: "monitoring" };
  const labels: Partial<Record<typeof stage, string>> = {
    starting: "Starting", waiting_for_data: "Waiting for data", collecting_training: "Learning",
    collecting_calibration: "Calibrating", training: "Training",
  };
  return { label: `${labels[stage] ?? "Starting"}${service.shadow ? " · shadow" : ""}`, tone: "neutral", category: "preparing" };
}
