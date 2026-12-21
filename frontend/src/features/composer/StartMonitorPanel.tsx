import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { systemApi } from "@/domain/system/systemApi";
import { getErrorMessage } from "@/lib/errors";
import { LOCALE } from "@/lib/locale";
import type { ComponentGraphMonitorStarted, SystemStream } from "@/types/api.generated";
import type { SystemSnapshot } from "@/types/system";
import { composerApi } from "./api";
import { inputReadings, type Graph } from "./graph";

function readingOptionLabel(reading: SystemStream, recorded: boolean): string {
  const suffix = recorded ? "" : " (not recorded)";
  return `${reading.label} · ${reading.id}${suffix}`;
}

function normalizeBindings(graph: Graph, raw: Record<string, string[]>): Record<string, string[]> {
  return Object.fromEntries(
    graph.inputs.map(input => {
      const width = inputReadings(input).length;
      const kept = raw[input.id] ?? [];
      return [input.id, Array.from({ length: width }, (_, index) => kept[index] ?? "")];
    }),
  );
}

/** Side panel to bind graph inputs to catalogue readings and start a shadow or live monitor. */
export function StartMonitorPanel({
  graph,
  disabled,
  onClose,
  initialDisplayName,
  initialShadow = true,
  initialMaxStaleMs,
  initialBindings,
}: {
  graph: Graph;
  disabled: boolean;
  onClose: () => void;
  initialDisplayName?: string;
  initialShadow?: boolean;
  initialMaxStaleMs?: number | null;
  initialBindings?: Record<string, string[]>;
}) {
  const [displayName, setDisplayName] = useState(() => initialDisplayName?.trim() || graph.title.trim() || "Component monitor");
  const [shadow, setShadow] = useState(initialShadow);
  const [maxStaleMs, setMaxStaleMs] = useState(() => initialMaxStaleMs != null ? String(initialMaxStaleMs) : "");
  const [rawBindings, setRawBindings] = useState<Record<string, string[]>>(() => normalizeBindings(graph, initialBindings ?? {}));
  const [snapshot, setSnapshot] = useState<SystemSnapshot | null>(null);
  const [loadingCatalogue, setLoadingCatalogue] = useState(true);
  const [catalogueError, setCatalogueError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const [started, setStarted] = useState<ComponentGraphMonitorStarted | null>(null);

  const bindings = useMemo(() => normalizeBindings(graph, rawBindings), [graph, rawBindings]);

  useEffect(() => {
    const controller = new AbortController();
    void systemApi.get({ signal: controller.signal })
      .then(result => {
        setSnapshot(result);
        setLoadingCatalogue(false);
      })
      .catch(reason => {
        if (controller.signal.aborted) return;
        setCatalogueError(getErrorMessage(reason));
        setLoadingCatalogue(false);
      });
    return () => controller.abort();
  }, []);

  const numericReadings = useMemo(() => {
    if (!snapshot) return [];
    const runtimeBindings = snapshot.runtime.bindings ?? {};
    return snapshot.document.readings
      .filter(reading => reading.value_type === "number")
      .map(reading => {
        const mode = runtimeBindings[reading.id]?.policy?.mode;
        return { reading, recorded: mode !== undefined && mode !== "off" };
      })
      .sort((a, b) => Number(b.recorded) - Number(a.recorded) || a.reading.label.localeCompare(b.reading.label, LOCALE));
  }, [snapshot]);

  const setSlot = (inputId: string, index: number, value: string) => {
    setRawBindings(previous => {
      const normalized = normalizeBindings(graph, previous);
      return {
        ...normalized,
        [inputId]: (normalized[inputId] ?? []).map((item, at) => (at === index ? value : item)),
      };
    });
  };

  const allBound = graph.inputs.length > 0 && graph.inputs.every(input => {
    const slots = bindings[input.id] ?? [];
    return slots.length === inputReadings(input).length && slots.every(id => id.length > 0);
  });

  const parsedMaxStale = maxStaleMs.trim() === "" ? null : Number(maxStaleMs);
  const maxStaleValid = parsedMaxStale === null || (Number.isInteger(parsedMaxStale) && parsedMaxStale > 0);
  const canSubmit = !disabled && !submitting && displayName.trim().length > 0 && allBound && maxStaleValid;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setSubmitError("");
    setStarted(null);
    try {
      const result = await composerApi.startMonitor({
        display_name: displayName.trim(),
        graph: graph as unknown as Record<string, unknown>,
        bindings,
        shadow,
        max_stale_ms: parsedMaxStale,
      });
      setStarted(result);
    } catch (reason) {
      setSubmitError(getErrorMessage(reason));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="cp-panel-section" aria-label="Start monitor">
      <h3>Start monitor</h3>
      <p className="cp-muted">
        Bind each graph input to a recorded numeric reading from the catalogue, then start a shadow or live monitor.
      </p>
      <form className="cp-start-form" onSubmit={event => void handleSubmit(event)}>
        <label className="cp-start-field">
          Monitor name
          <input
            type="text"
            value={displayName}
            onChange={event => setDisplayName(event.target.value)}
            required
          />
        </label>

        <label className="cp-start-toggle">
          <input
            type="checkbox"
            checked={shadow}
            onChange={event => setShadow(event.target.checked)}
          />
          <span>Run in shadow mode</span>
        </label>
        <p className="cp-muted">
          {shadow
            ? "Shadow monitors score live readings side-by-side without sending alerts. Tested, reviewed and live components can run in shadow."
            : "Live monitors send alerts and require every component in the graph to be reviewed or live."}
        </p>

        <label className="cp-start-field">
          Max stale (ms, optional)
          <input
            type="number"
            min={1}
            step={1}
            placeholder="No staleness limit"
            value={maxStaleMs}
            onChange={event => setMaxStaleMs(event.target.value)}
          />
        </label>
        {!maxStaleValid && <p className="cp-error" role="alert">Give a whole number greater than 0, or leave blank.</p>}

        {loadingCatalogue && <p className="cp-muted">Loading catalogue readings…</p>}
        {catalogueError && <p className="cp-error" role="alert">Could not load catalogue readings: {catalogueError}</p>}
        {!loadingCatalogue && !catalogueError && numericReadings.length === 0 && (
          <p className="cp-muted">
            No numeric readings are in the catalogue yet. Configure a source and start recording readings first.
          </p>
        )}

        {graph.inputs.map(input => {
          const slots = inputReadings(input);
          const selected = bindings[input.id] ?? [];
          return (
            <fieldset key={input.id} className="cp-wiring">
              <legend>Input <code>{input.id}</code></legend>
              {slots.map((slot, index) => {
                const slotHint = [slot.source, slot.entity, slot.field].filter(Boolean).join(" / ") || `Reading ${index + 1}`;
                return (
                  <label key={`${input.id}-${index}`}>
                    <span>{slots.length === 1 ? slotHint : `#${index + 1} (${slotHint})`}</span>
                    <select
                      aria-label={`${input.id} reading ${index + 1}`}
                      value={selected[index] ?? ""}
                      onChange={event => setSlot(input.id, index, event.target.value)}
                    >
                      <option value="">Choose a reading</option>
                      {numericReadings.map(({ reading, recorded }) => (
                        <option key={reading.id} value={reading.id}>
                          {readingOptionLabel(reading, recorded)}
                        </option>
                      ))}
                    </select>
                  </label>
                );
              })}
            </fieldset>
          );
        })}

        {submitError && <p className="cp-error" role="alert">{submitError}</p>}
        {started && (
          <div className="cp-success" role="status">
            <strong>{started.shadow ? "Shadow" : "Live"} monitor started:</strong> {started.display_name} (<code>{started.monitor_id}</code>).{" "}
            <Link to={`/?service=${encodeURIComponent(started.monitor_id)}`}>Open monitor</Link>
          </div>
        )}

        <div className="cp-panel-actions">
          <button type="submit" className="is-primary" disabled={!canSubmit}>
            {submitting ? "Starting…" : shadow ? "Start shadow monitor" : "Start live monitor"}
          </button>
          <button type="button" onClick={onClose}>Close</button>
        </div>
      </form>
    </section>
  );
}
