import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { ArrowUpRight, Bot, Download, Play, X } from "lucide-react";
import { LOCALE } from "@/lib/locale";
import { CardView } from "./CardView";
import { ComposerCanvas } from "./ComposerCanvas";
import { StartMonitorPanel } from "./StartMonitorPanel";
import { graphIssues, inputReadings, libraryOf, type Graph, type LibraryEntry } from "./graph";
import { downloadGraphJson, summarizeGraphReadiness, type GraphReplaySummary } from "./graphMeta";
import { placeAll, type Positions } from "./layout";

const READING_NAME_ISSUE = "Name the source, entity and field of every reading.";

function formatPercent(value: number | null): string {
  return value === null ? "—" : `${Math.round(value * 100)}%`;
}

/**
 * Interactive full-viewport inspection overlay for a component graph.
 * Lets members pan/zoom the DAG, inspect node cards/settings, approve component reviews,
 * or start a shadow/live monitor without leaving their conversation.
 */
export function GraphInspectModal({
  open,
  graph,
  title,
  savedGraphId,
  positions,
  entries,
  initialBindings,
  initialStartMonitor = false,
  replaySummary,
  canManageMonitors,
  onRefreshComponent,
  onClose,
}: {
  open: boolean;
  graph: Graph;
  title: string;
  savedGraphId?: string;
  positions?: Positions;
  entries: LibraryEntry[];
  initialBindings?: Record<string, string[]>;
  initialStartMonitor?: boolean;
  replaySummary?: GraphReplaySummary | null;
  canManageMonitors: boolean;
  onRefreshComponent?: (componentId: string) => void | Promise<void>;
  onClose: () => void;
}) {
  const [selected, setSelected] = useState<string>();
  const [startMode, setStartMode] = useState(initialStartMonitor);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const library = useMemo(() => libraryOf(entries), [entries]);
  const placed = useMemo(() => placeAll(graph, positions), [graph, positions]);
  const issues = useMemo(() => graphIssues(graph, library), [graph, library]);
  const startIssues = useMemo(
    () => issues.filter(issue => issue.message !== READING_NAME_ISSUE),
    [issues],
  );
  const readiness = useMemo(() => summarizeGraphReadiness(graph, library), [graph, library]);

  if (!open) return null;

  const selectedNode = selected ? graph.nodes.find(node => node.id === selected) : undefined;
  const selectedEntry = selectedNode ? library.get(selectedNode.component) : undefined;
  const selectedInput = selected ? graph.inputs.find(input => input.id === selected) : undefined;
  const designsHref = savedGraphId ? `/designs?saved=${encodeURIComponent(savedGraphId)}` : "/designs";

  return createPortal(
    <div
      className="cp-modal-backdrop"
      role="presentation"
      onMouseDown={event => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="cp-modal cp-composer" role="dialog" aria-modal="true" aria-label={`Inspect ${title}`}>
        <header className="cp-modal-head">
          <div className="cp-modal-title">
            <h2>{title}</h2>
            <p className="cp-muted">
              {graph.inputs.length} {graph.inputs.length === 1 ? "input" : "inputs"} ·{" "}
              {graph.nodes.length} {graph.nodes.length === 1 ? "step" : "steps"} · {readiness.summaryLine}
            </p>
          </div>
          <div className="cp-modal-actions">
            {canManageMonitors && <button
              type="button"
              className="is-primary"
              disabled={startIssues.length > 0}
              title={startIssues.length ? "Fix graph issues before starting a monitor." : undefined}
              onClick={() => { setStartMode(active => !active); setSelected(undefined); }}
            >
              <Play size={13} aria-hidden="true" />
              <span>{startMode ? "Back to overview" : "Start monitor"}</span>
            </button>}
            <Link className="cp-modal-link" to={designsHref} onClick={onClose}>
              <span>Edit in Designs</span>
              <ArrowUpRight size={13} aria-hidden="true" />
            </Link>
            <button type="button" onClick={() => downloadGraphJson(graph, title)}>
              <Download size={13} aria-hidden="true" />
              <span>Export .graph.json</span>
            </button>
            <button type="button" aria-label="Close graph inspector" onClick={onClose}>
              <X size={15} aria-hidden="true" />
            </button>
          </div>
        </header>

        <div className="cp-modal-body">
          <ComposerCanvas
            graph={graph}
            library={library}
            issues={issues}
            positions={placed}
            selected={selected}
            readOnly
            onSelect={id => { setSelected(id); if (id) setStartMode(false); }}
          />
          <aside className="cp-panel" aria-label="Graph details">
            {startMode ? <StartMonitorPanel
              graph={graph}
              disabled={startIssues.length > 0}
              initialDisplayName={title}
              initialBindings={initialBindings}
              onClose={() => setStartMode(false)}
            /> : selectedNode ? <section className="cp-panel-section" aria-label="Step details">
              <h3>{selectedEntry?.card.title ?? selectedNode.component} <code>{selectedNode.id}</code></h3>
              {Object.keys(selectedNode.settings).length > 0 && <dl className="cp-card-facts">
                {Object.entries(selectedNode.settings).map(([key, value]) => <div key={key} className="cp-setting-row">
                  <dt>{key}</dt><dd><code>{String(value)}</code></dd>
                </div>)}
              </dl>}
              {selectedEntry
                ? <CardView entry={selectedEntry} canCurate={canManageMonitors} onRefresh={onRefreshComponent} />
                : <p className="cp-muted">Component <code>{selectedNode.component}</code> is not in the loaded library.</p>}
            </section> : selectedInput ? <section className="cp-panel-section" aria-label="Input details">
              <h3>Input <code>{selectedInput.id}</code></h3>
              {initialBindings?.[selectedInput.id]?.length ? <>
                <p className="cp-muted">Bound readings:</p>
                <ul className="cp-inspect-list">
                  {initialBindings[selectedInput.id]!.map(id => <li key={id}><code>{id}</code></li>)}
                </ul>
              </> : <ul className="cp-inspect-list">
                {inputReadings(selectedInput).map((reading, index) => <li key={index}>
                  {[reading.source, reading.entity, reading.field].filter(Boolean).join(" / ") || "Unbound reading"}
                </li>)}
              </ul>}
            </section> : <section className="cp-panel-section" aria-label="Graph overview">
              <h3>Overview</h3>
              <p className="cp-muted">Select any step or input on the canvas to inspect its ports, settings, source, or review controls.</p>
              {replaySummary && <div className="cp-inspect-box">
                <h4>Replay verdict</h4>
                <p className="cp-muted">
                  {replaySummary.passed ? "Ran every tick" : "Stopped with a failure"} ·{" "}
                  {replaySummary.ticks.toLocaleString(LOCALE)} ticks ·{" "}
                  {replaySummary.fired_count === 0 ? "never fired" : replaySummary.fired_count === 1 ? "fired once" : `fired ${replaySummary.fired_count.toLocaleString(LOCALE)} times`}
                </p>
                {replaySummary.labels && <dl className="cp-card-facts">
                  <dt>Precision</dt><dd>{formatPercent(replaySummary.labels.precision)}</dd>
                  <dt>Recall</dt><dd>{formatPercent(replaySummary.labels.recall)} ({replaySummary.labels.caught}/{replaySummary.labels.total_labels})</dd>
                  {replaySummary.labels.median_delay_seconds !== null && <><dt>Median delay</dt><dd>{Math.round(replaySummary.labels.median_delay_seconds)} s</dd></>}
                </dl>}
              </div>}
              <div className="cp-inspect-box">
                <h4>Components ({readiness.components.length})</h4>
                <ul className="cp-inspect-components">
                  {readiness.components.map(item => {
                    const node = graph.nodes.find(candidate => candidate.component === item.component);
                    return <li key={item.component}>
                      <button type="button" onClick={() => { if (node) setSelected(node.id); }}>
                        <span className="cp-library-title">
                          {item.title}
                          {item.agent && <span className="cp-agent-mark"><Bot size={12} aria-hidden />Agent</span>}
                        </span>
                        <span className={`cp-stage-mark${item.waitingReview ? " is-waiting" : ""}`}>{item.label}</span>
                      </button>
                    </li>;
                  })}
                </ul>
              </div>
            </section>}
          </aside>
        </div>
      </div>
    </div>,
    document.body,
  );
}
