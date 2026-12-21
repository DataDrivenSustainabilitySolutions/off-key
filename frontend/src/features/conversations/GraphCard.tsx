import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, Bot, Download, GitBranch, Maximize2, Play, TriangleAlert } from "lucide-react";
import { useAuth } from "@/auth/AuthContext";
import { LOCALE } from "@/lib/locale";
import type { GraphPart } from "@/types/api.generated";
import { composerApi, mergeLibraryEntries, toLibraryEntry } from "../composer/api";
import { libraryOf, type LibraryEntry } from "../composer/graph";
import { GraphInspectModal } from "../composer/GraphInspectModal";
import { GraphPreviewSvg } from "../composer/GraphPreviewSvg";
import {
  BUILT_IN_ENTRIES,
  downloadGraphJson,
  parseGraphReplaySummary,
  parsePositions,
  summarizeGraphReadiness,
  tryParseGraph,
} from "../composer/graphMeta";
import "../composer/composer.css";

const BUILT_IN_IDS = new Set(BUILT_IN_ENTRIES.map(entry => entry.component));

function formatPercent(value: number | null): string {
  return value === null ? "—" : `${Math.round(value * 100)}%`;
}

function formatFiredCount(count: number, perDay: number | null): string {
  const base = count === 0 ? "Never fired" : count === 1 ? "Fired once" : `Fired ${count.toLocaleString(LOCALE)} times`;
  if (perDay === null || count === 0) return base;
  return `${base} (${perDay < 1 ? perDay.toFixed(2) : perDay.toFixed(1)}/day)`;
}

/**
 * Compact, interactive-on-demand card for a component graph inside a chat message.
 * Renders a pure static SVG DAG preview inline (no scroll/zoom hijack) and opens
 * the full interactive inspection overlay on click.
 */
export function GraphCard({ part }: { part: GraphPart }) {
  const { can } = useAuth();
  const heading = useId();
  const [liveEntries, setLiveEntries] = useState<LibraryEntry[]>([]);
  const [inspecting, setInspecting] = useState(false);
  const [startOnOpen, setStartOnOpen] = useState(false);

  const graph = useMemo(() => tryParseGraph(part.graph), [part.graph]);
  const positions = useMemo(() => parsePositions(part.layout), [part.layout]);
  const replaySummary = useMemo(() => parseGraphReplaySummary(part.replay), [part.replay]);

  const needsLiveLibrary = useMemo(
    () => Boolean(graph?.nodes.some(node => !BUILT_IN_IDS.has(node.component))),
    [graph],
  );

  useEffect(() => {
    if (!needsLiveLibrary) return;
    const controller = new AbortController();
    void composerApi.loadLiveLibraryEntries({ signal: controller.signal }).then(
      entries => {
        if (!controller.signal.aborted && entries.length > 0) setLiveEntries(entries);
      },
      () => {
        // Fall back to built-in metadata when the live library cannot be reached.
      },
    );
    return () => controller.abort();
  }, [needsLiveLibrary]);

  const refreshComponent = useCallback(async (componentId: string) => {
    try {
      const view = await composerApi.getComponent(componentId);
      const entry = toLibraryEntry(view);
      if (!entry) return;
      setLiveEntries(previous => mergeLibraryEntries(previous, [entry]));
    } catch {
      // Keep existing library state if reload fails.
    }
  }, []);

  const entries = useMemo(() => mergeLibraryEntries(BUILT_IN_ENTRIES, liveEntries), [liveEntries]);
  const library = useMemo(() => libraryOf(entries), [entries]);
  const readiness = useMemo(() => (graph ? summarizeGraphReadiness(graph, library) : null), [graph, library]);

  const title = (part.name || graph?.title || "Component graph").trim();
  const designsHref = part.saved_graph_id
    ? `/designs?saved=${encodeURIComponent(part.saved_graph_id)}`
    : "/designs";
  const canManageMonitors = can("manage_monitors");

  if (!graph || !readiness) {
    return (
      <section className="chat-component chat-graph-card" aria-labelledby={heading}>
        <header>
          <GitBranch size={16} aria-hidden="true" />
          <h3 id={heading}>{title}</h3>
        </header>
        <p className="chat-error" role="status">
          <TriangleAlert size={14} aria-hidden="true" />
          <span>This graph could not be displayed.</span>
        </p>
        <div className="chat-component-actions">
          <Link className="chat-component-action" to={designsHref}>
            <span>Open Designs</span>
            <ArrowUpRight size={13} aria-hidden="true" />
          </Link>
        </div>
      </section>
    );
  }

  const customComponents = readiness.components.filter(item => !item.builtIn);

  return (
    <section className="chat-component chat-graph-card" aria-labelledby={heading}>
      <header>
        <GitBranch size={16} aria-hidden="true" />
        <h3 id={heading}>{title}</h3>
        <span className="chat-muted">
          {graph.inputs.length} {graph.inputs.length === 1 ? "input" : "inputs"} ·{" "}
          {graph.nodes.length} {graph.nodes.length === 1 ? "step" : "steps"}
        </span>
      </header>

      <button
        type="button"
        className="chat-graph-preview"
        aria-label={`Inspect ${title} interactively`}
        onClick={() => {
          setStartOnOpen(false);
          setInspecting(true);
        }}
      >
        <GraphPreviewSvg graph={graph} positions={positions} library={library} />
        <span className="chat-graph-preview-hint" aria-hidden="true">
          <Maximize2 size={12} />
          <span>Inspect</span>
        </span>
      </button>

      <p className="chat-component-meta">
        <span>{readiness.summaryLine}</span>
      </p>

      {customComponents.length > 0 && (
        <ul className="chat-graph-steps" aria-label="Custom components in this graph">
          {customComponents.map(item => (
            <li key={item.component}>
              {item.agent && <Bot size={12} aria-hidden="true" />}
              <span>{item.title}</span>
              <span className={`chat-graph-stage${item.waitingReview ? " is-waiting" : ""}`}>{item.label}</span>
            </li>
          ))}
        </ul>
      )}

      {replaySummary && (
        <div className="chat-graph-replay">
          <p className="chat-component-meta">
            <span>{replaySummary.passed ? "Replay passed" : "Replay stopped with a failure"}</span>
            <span>{replaySummary.ticks.toLocaleString(LOCALE)} ticks</span>
            <span>{formatFiredCount(replaySummary.fired_count, replaySummary.fired_per_day)}</span>
          </p>
          {replaySummary.failure_reason && (
            <p className="chat-error" role="status">
              <TriangleAlert size={14} aria-hidden="true" />
              <span>{replaySummary.failure_reason}</span>
            </p>
          )}
          {replaySummary.labels && (
            <dl className="chat-graph-metrics" aria-label="Replay accuracy">
              <div>
                <dt>Precision</dt>
                <dd>{formatPercent(replaySummary.labels.precision)}</dd>
              </div>
              <div>
                <dt>Recall</dt>
                <dd>
                  {formatPercent(replaySummary.labels.recall)} ({replaySummary.labels.caught}/
                  {replaySummary.labels.total_labels})
                </dd>
              </div>
              {replaySummary.labels.median_delay_seconds !== null && (
                <div>
                  <dt>Median delay</dt>
                  <dd>{Math.round(replaySummary.labels.median_delay_seconds)} s</dd>
                </div>
              )}
            </dl>
          )}
        </div>
      )}

      <div className="chat-component-actions">
        <button
          type="button"
          className="chat-component-action"
          onClick={() => {
            setStartOnOpen(false);
            setInspecting(true);
          }}
        >
          <Maximize2 size={13} aria-hidden="true" />
          <span>Inspect</span>
        </button>
        {canManageMonitors && (
          <button
            type="button"
            className="chat-component-action is-primary"
            onClick={() => {
              setStartOnOpen(true);
              setInspecting(true);
            }}
          >
            <Play size={13} aria-hidden="true" />
            <span>Start monitor</span>
          </button>
        )}
        <Link className="chat-component-action" to={designsHref}>
          <span>Edit in Designs</span>
          <ArrowUpRight size={13} aria-hidden="true" />
        </Link>
        <button
          type="button"
          className="chat-component-action"
          onClick={() => downloadGraphJson(graph, title)}
        >
          <Download size={13} aria-hidden="true" />
          <span>Export .graph.json</span>
        </button>
      </div>

      {inspecting && (
        <GraphInspectModal
          key={startOnOpen ? "start" : "inspect"}
          open
          graph={graph}
          title={title}
          savedGraphId={part.saved_graph_id ?? undefined}
          positions={positions}
          entries={entries}
          initialBindings={part.bindings ?? undefined}
          initialStartMonitor={startOnOpen}
          replaySummary={replaySummary}
          canManageMonitors={canManageMonitors}
          onRefreshComponent={refreshComponent}
          onClose={() => setInspecting(false)}
        />
      )}
    </section>
  );
}
