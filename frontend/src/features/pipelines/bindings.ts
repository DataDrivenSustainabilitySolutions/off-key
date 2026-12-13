import type { ActiveService } from "@/types/monitoring";
import { monitoringTargetId, type MonitoringTarget } from "@/domain/monitoring/serviceModel";
import type { PipelineDefinition, PipelineServiceView } from "./contracts";

/**
 * Whether a reading's unit fits an input's declared unit. A reading whose unit
 * is unknown fits any input, as the server and the Dojo agree; only two known
 * units that differ are a mismatch.
 */
export const unitFits = (slotUnit?: string | null, readingUnit?: string | null) =>
  slotUnit == null || readingUnit == null || slotUnit === readingUnit;

/** Whether a reading's value type matches an input slot's declared value type. */
export const valueTypeFits = (slotType?: string | null, readingType?: string | null) =>
  (slotType ?? "number") === (readingType ?? "number");

/** Suggest only unambiguous matches; never guess between two equivalent readings. */
export function suggestBindings(slots: PipelineDefinition["input_slots"], target?: MonitoringTarget, previous: Record<string, string> = {}) {
  const bindings: Record<string, string> = {};
  const used = new Set<string>();
  for (const slot of slots) {
    const candidates = target?.inputs.filter((input) => input.binding.policy.mode !== "off"
      && !used.has(input.stream.id)
      && valueTypeFits(slot.value_type, input.stream.value_type)
      && unitFits(slot.unit, input.stream.unit)) ?? [];
    const exact = candidates.filter((input) => input.stream.label === slot.label);
    const chosen = candidates.find((input) => input.stream.id === previous[slot.id])
      ?? (exact.length === 1 ? exact[0] : candidates.length === 1 ? candidates[0] : undefined);
    if (chosen) { bindings[slot.id] = chosen.stream.id; used.add(chosen.stream.id); }
  }
  return bindings;
}

export function bindingsReady(slots: PipelineDefinition["input_slots"], target: MonitoringTarget | undefined,
  bindings: Record<string, string>, owned: (id: string) => boolean) {
  return slots.length > 0 && new Set(slots.map((slot) => bindings[slot.id])).size === slots.length
    && slots.every((slot) => target?.inputs.some((input) => input.stream.id === bindings[slot.id]
      && input.binding.policy.mode !== "off" && !owned(input.stream.id)
      && valueTypeFits(slot.value_type, input.stream.value_type)
      && unitFits(slot.unit, input.stream.unit)));
}

/** The predecessor run's slot-to-reading bindings. */
export const previousBindings = (predecessor?: PipelineServiceView): Record<string, string> =>
  Object.fromEntries((predecessor?.run?.execution?.bindings ?? []).map((binding) => [binding.slot_id, binding.reading_id]));

/** Whether another active service (not the one being replaced) already monitors a reading. */
export function readingOwnedElsewhere(services: ActiveService[], byStream: Map<string, Set<string>>, replaceServiceId?: string) {
  const active = new Set(services.filter((service) => service.active && service.id !== replaceServiceId).map((service) => service.id));
  return (readingId: string) => [...(byStream.get(readingId) ?? [])].some((id) => active.has(id));
}

/**
 * The target a replacement starts on: the workspace's explicit target, else
 * the device or broker of the predecessor's first reading when it started,
 * else the target that holds any of the predecessor's readings today.
 */
export const predecessorSource = (predecessor?: PipelineServiceView) => {
  const reading = predecessor?.run?.binding_metadata?.readings[0];
  return reading && monitoringTargetId(reading.device_id
    ? { kind: "device", id: reading.device_id } : { kind: "broker", id: reading.broker_id });
};

export const predecessorTarget = (targets: MonitoringTarget[], predecessor?: PipelineServiceView) =>
  targets.find((target) => target.inputs.some((input) =>
    predecessor?.run?.execution?.bindings.some((binding) => binding.reading_id === input.stream.id)))?.id;

/** The target that holds the most suggested readings; the first such target on a tie. */
export function suggestedTarget(targets: MonitoringTarget[], suggested: Record<string, string>) {
  const readings = new Set(Object.values(suggested));
  let best: { id: string; count: number } | undefined;
  for (const target of targets) {
    const count = target.inputs.filter((input) => readings.has(input.stream.id)).length;
    if (count && count > (best?.count ?? 0)) best = { id: target.id, count };
  }
  return best?.id;
}
