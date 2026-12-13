import { useId } from "react";
import { PIPELINE_LIMITS } from "@/types/pipelines.generated";
import type { MonitoringTarget } from "@/domain/monitoring/serviceModel";

export function PipelineReadingPicker({ target, selected, disabled, owned, onChange }: {
  target?: MonitoringTarget; selected: string[]; disabled: boolean;
  owned: (id: string) => boolean; onChange: (selected: string[]) => void;
}) {
  const descriptionId = useId();
  if (!target) return null;
  const available = target.inputs.filter((input) => input.binding.policy.mode !== "off" && !owned(input.stream.id));
  return <fieldset className="pl-reading-picker" disabled={disabled}>
    <legend>Readings to monitor</legend>
    <div className="pl-reading-actions">
      <button type="button" disabled={!available.length} onClick={() => onChange(available.slice(0, PIPELINE_LIMITS.slots).map((input) => input.stream.id))}>Select all available</button>
      <button type="button" disabled={!selected.length} onClick={() => onChange([])}>Clear</button>
    </div>
    <div className="pl-reading-options">
      {target.inputs.map((input, index) => {
        const checked = selected.includes(input.stream.id);
        const reason = input.binding.policy.mode === "off" ? "Not recorded" : owned(input.stream.id) ? "Already monitored"
          : !checked && selected.length >= PIPELINE_LIMITS.slots ? `${PIPELINE_LIMITS.slots} reading limit` : "";
        const typeNote = input.stream.value_type && input.stream.value_type !== "number" ? input.stream.value_type : "";
        const description = [input.stream.unit, typeNote, reason].filter(Boolean).join(" · ");
        return <label className="pl-reading-option" key={input.stream.id}>
          <input type="checkbox" aria-label={`Monitor ${input.stream.label}`} aria-describedby={description ? `${descriptionId}-${index}` : undefined}
            checked={checked} disabled={!checked && !!reason}
            onChange={(event) => onChange(event.target.checked ? [...selected, input.stream.id] : selected.filter((id) => id !== input.stream.id))} />
          <span>{input.stream.label}{description && <small id={`${descriptionId}-${index}`}>{description}</small>}</span>
        </label>;
      })}
    </div>
  </fieldset>;
}
