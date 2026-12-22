import { ParameterFields, type FieldDescriptor } from "@/components/parameter-editor/ParameterFields";
import { SensorAttributions } from "@/components/SensorAttributions";
import type { SensorAttributionItem } from "@/lib/attributions";
import type { JsonValue } from "@/types/monitoring";
import { CardView } from "./CardView";
import { arriving, fullValue, type PortValue } from "./recording";
import {
  connect, disconnect, feeders, inputReadings, portRef, settingIssue, type Graph, type GraphInput, type GraphIssue, type Library, type Reading, type SettingSpec, type SettingValue,
} from "./graph";

/** The settings form field for one entry of a card's settings schema. */
function field(spec: SettingSpec): FieldDescriptor {
  const kind = spec.kind;
  const base = { name: spec.name, label: spec.name.replace(/_/g, " "), description: spec.description, has_default: true };
  if ("integer" in kind) return { ...base, type: "integer", default: kind.integer.default, minimum: kind.integer.min, maximum: kind.integer.max };
  if ("number" in kind) return { ...base, type: "number", default: kind.number.default, minimum: kind.number.min, maximum: kind.number.max };
  if ("boolean" in kind) return { ...base, type: "boolean", default: kind.boolean.default };
  return { ...base, type: "enum", default: kind.choice.default, options: kind.choice.options };
}

function ReadingFields({ reading, index, onChange }: { reading: Reading; index: number; onChange: (reading: Reading) => void }) {
  return <fieldset className="cp-reading">
    <legend>Reading {index + 1}</legend>
    {(["source", "entity", "field"] as const).map(key => <label key={key}>{key}
      <input value={reading[key]} onChange={event => onChange({ ...reading, [key]: event.target.value })} /></label>)}
  </fieldset>;
}

function InputPanel({ input, onChange, onRemove }: { input: GraphInput; onChange: (input: GraphInput) => void; onRemove: () => void }) {
  const readings = inputReadings(input);
  const update = (next: Reading[]) => onChange(next.length === 1 ? { id: input.id, reading: next[0]! } : { id: input.id, readings: next });
  return <section className="cp-panel-section" aria-label="Graph input">
    <h3>{readings.length === 1 ? "Reading" : `${readings.length} readings`} <code>{input.id}</code></h3>
    <p className="cp-muted">{readings.length === 1
      ? "One reading gives one value per tick."
      : `These readings go out together as ${readings.length} features; a step written for one feature runs once for each.`}</p>
    {readings.map((reading, index) => <ReadingFields key={index} reading={reading} index={index}
      onChange={next => update(readings.map((item, at) => at === index ? next : item))} />)}
    <div className="cp-panel-actions">
      <button type="button" onClick={() => update([...readings, { ...readings[readings.length - 1]! }])}>Add a reading</button>
      {readings.length > 1 && <button type="button" onClick={() => update(readings.slice(0, -1))}>Remove the last reading</button>}
      <button type="button" className="is-destructive" onClick={onRemove}>Remove input</button>
    </div>
  </section>;
}

/** What each port of the selected item carried at the replay's current tick. */
function TickValues({ ports, attributions }: {
  ports: { name: string; value: PortValue | undefined }[];
  attributions?: readonly SensorAttributionItem[];
}) {
  return <section className="cp-tick" aria-label="At this tick">
    <h3>At this tick</h3>
    <dl>{ports.map(port => <div key={port.name}><dt><code>{port.name}</code></dt>
      {fullValue(port.value).map((line, index) => <dd key={index}>{line}</dd>)}</div>)}</dl>
    {attributions && attributions.length > 0 && (
      <SensorAttributions
        items={attributions}
        heading="Step sensor contributions"
        note="Share of this step's score at this tick."
      />
    )}
  </section>;
}

/** What opens for the selected item: a graph input's readings, or a node's card and settings. */
export function NodePanel({ graph, library, issues, selected, values, attributions, onChange, onRemove }: {
  graph: Graph; library: Library; issues: GraphIssue[]; selected: string;
  /** Every port's value at the replay's current tick, when a replay is open. */
  values?: Record<string, PortValue>;
  /** Normalized per-sensor attributions for the selected node at the current tick. */
  attributions?: readonly SensorAttributionItem[];
  onChange: (graph: Graph) => void; onRemove: (id: string) => void;
}) {
  const input = graph.inputs.find(item => item.id === selected);
  if (input) return <>
    {values && <TickValues ports={[{ name: input.id, value: values[input.id] }]} />}
    <InputPanel input={input} onRemove={() => onRemove(input.id)}
      onChange={next => onChange({ ...graph, inputs: graph.inputs.map(item => item.id === input.id ? next : item) })} />
  </>;
  const node = graph.nodes.find(item => item.id === selected);
  if (!node) return null;
  const entry = library.get(node.component);
  const own = issues.filter(issue => issue.node === node.id);
  const specs = entry?.card.settings ?? [];
  const settingIssues = specs.flatMap(spec => {
    const message = settingIssue(spec, node.settings[spec.name]);
    return message ? [{ path: [spec.name], message }] : [];
  });
  const wiring = entry && entry.card.inputs.length > 0 && <fieldset className="cp-wiring">
    <legend>Inputs</legend>
    {entry.card.inputs.map(port => {
      const to = portRef(node.id, port.name);
      const current = graph.wires.find(wire => wire.to === to);
      const options = feeders(graph, library, to);
      return <label key={port.name}><code>{port.name}</code> fed by
        <select value={current?.from ?? ""} onChange={event => onChange(event.target.value
          ? connect(graph, event.target.value, to) : current ? disconnect(graph, current) : graph)}>
          <option value="">Nothing yet</option>
          {current && !options.includes(current.from) && <option value={current.from}>{current.from}</option>}
          {options.map(from => <option key={from} value={from}>{from}</option>)}
        </select></label>;
    })}
  </fieldset>;
  return <section className="cp-panel-section" aria-label="Step">
    {own.length > 0 && <ul className="cp-issues" aria-label="Issues">{own.map((issue, index) => <li key={index}>{issue.message}</li>)}</ul>}
    {entry ? <>
      {values && <TickValues attributions={attributions} ports={[
        ...entry.card.inputs.map(port => ({ name: `${port.name} (in)`,
          value: arriving(port, values[graph.wires.find(wire => wire.to === portRef(node.id, port.name))?.from ?? ""]) })),
        ...entry.card.outputs.map(port => ({ name: `${port.name} (out)`, value: values[portRef(node.id, port.name)] })),
      ]} />}
      <CardView entry={entry} />
      {wiring}
      <h3 className="cp-settings-heading">Settings <code>{node.id}</code></h3>
      {specs.length === 0 ? <p className="cp-muted">This component has no settings.</p>
        : <ParameterFields fields={specs.map(field)} values={node.settings as Record<string, JsonValue>} prefix={`cp-${node.id}`}
          issues={settingIssues}
          onChange={values => onChange({ ...graph, nodes: graph.nodes.map(item => item.id === node.id
            ? { ...item, settings: Object.fromEntries(specs.map(spec => [spec.name,
              (values[spec.name] ?? field(spec).default) as SettingValue])) } : item) })} />}
    </> : <p>The library has no component {node.component}, so its card and settings cannot be shown.</p>}
    <div className="cp-panel-actions">
      <button type="button" className="is-destructive" onClick={() => onRemove(node.id)}>Remove step</button>
    </div>
  </section>;
}
