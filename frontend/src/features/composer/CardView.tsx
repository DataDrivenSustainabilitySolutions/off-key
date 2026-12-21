import { useEffect, useState } from "react";
import { Bot, Cpu, Download } from "lucide-react";
import { getErrorMessage } from "@/lib/errors";
import type { HostModelsView } from "@/types/api.generated";
import { composerApi } from "./api";
import { ComponentCuration, ExportSourceButton } from "./ComponentCuration";
import { hasWaitingReview, stageLabel } from "./curation";
import { typeName, type LibraryEntry, type Port } from "./graph";

const ROLE_HELP: Record<LibraryEntry["card"]["role"], string> = {
  transform: "Transform: turns values or features into features.",
  model: "Model: scores how unusual each tick looks.",
  calibrator: "Calibrator: turns a score into a p-value.",
  rule: "Rule: fires an event when something happened.",
  "post-processing": "Post-processing: turns an event into an alarm a member sees.",
};

function PortList({ label, ports }: { label: string; ports: Port[] }) {
  return <div className="cp-card-ports">
    <h4>{label}</h4>
    {ports.length === 0 ? <p className="cp-muted">None</p> : <ul>{ports.map(port => <li key={port.name}>
      <span className={`cp-swatch cp-type--${port.type}`} aria-hidden />
      <span><strong>{port.name}</strong> · {typeName(port.type, 2)}, {port.shape === "joint" ? "all features together" : "one feature at a time"}
        <small>{port.description}</small></span>
    </li>)}</ul>}
  </div>;
}

function RemoteModelStatus({
  canDownload,
  runtime,
}: {
  canDownload: boolean;
  runtime?: string;
}) {
  const [info, setInfo] = useState<HostModelsView | null>(null);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const expectedTask = runtime === "remote-inference" ? "score_window" : "forecast";

  useEffect(() => {
    const controller = new AbortController();
    void composerApi.listHostModels({ signal: controller.signal })
      .then(loaded => { if (!controller.signal.aborted) setInfo(loaded); })
      .catch(reason => { if (!controller.signal.aborted) setError(getErrorMessage(reason)); });
    return () => controller.abort();
  }, []);

  const triggerDownload = async (modelId: string) => {
    setDownloading(modelId);
    setError(null);
    try {
      const updated = await composerApi.downloadHostModel(modelId);
      setInfo(prev => prev ? {
        ...prev,
        models: prev.models.map(item => (item.id === updated.id ? updated : item)),
      } : prev);
    } catch (reason) {
      setError(getErrorMessage(reason));
    } finally {
      setDownloading(null);
    }
  };

  const visibleModels = info
    ? info.models.filter(model => (model.task ?? "forecast") === expectedTask)
    : [];

  return <section className="cp-curation" aria-label="Model service status">
    <div className="cp-curation-heading">
      <Cpu size={14} aria-hidden="true" />
      <span>{runtime === "remote-inference" ? "Model inference service" : "Forecast model service"}</span>
    </div>
    {error && <p className="cp-error" role="status">{error}</p>}
    {!info && !error && <p className="cp-curation-note">Checking model service…</p>}
    {info && !info.configured && <p className="cp-curation-note">
      Not configured on this server. Set <code>FORECAST_API_URL</code> (or <code>GPU_INFERENCE_API_URL</code>) to run host-backed models in monitors and server replays.
    </p>}
    {info && info.configured && !info.available && <p className="cp-error" role="status">
      {info.error || "Model inference service is unreachable."}
    </p>}
    {info && info.available && <ul className="cp-inspect-list">
      {visibleModels.map(model => <li key={model.id} className="cp-setting-row">
        <span>
          <code>{model.id}</code>
          {" "}
          <span className="cp-stage-mark">{model.device === "cuda" ? "GPU" : "CPU"}</span>
          {model.multivariate && <>{" "}<span className="cp-stage-mark">Multivariate</span></>}
        </span>
        <span>
          {model.status === "ready" ? "Ready"
            : model.status === "downloading" ? `Downloading${model.progress != null ? ` (${Math.round(model.progress * 100)}%)` : "…"}`
            : canDownload ? <button
              type="button"
              disabled={downloading === model.id}
              onClick={() => { void triggerDownload(model.id); }}
            >
              <Download size={12} aria-hidden="true" />{" "}
              {downloading === model.id ? "Starting…" : "Download"}
            </button> : model.status === "failed" ? "Failed" : "Not downloaded"}
        </span>
      </li>)}
    </ul>}
  </section>;
}

/** A component's card: what it does, who wrote it, its ports and its source. */
export function CardView({
  entry,
  canCurate = false,
  onRefresh,
}: {
  entry: LibraryEntry;
  canCurate?: boolean;
  onRefresh?: (componentId: string) => void | Promise<void>;
}) {
  const { card, author } = entry;
  const agent = author.kind === "agent";
  const isRemote = Boolean(entry.runtime?.startsWith("remote-"));
  const exportName = entry.component.split("@")[0] || card.title;
  return <article className="cp-card" aria-label={`${card.title} card`}>
    <header>
      <h3>{card.title}</h3>
      {isRemote && <span className="cp-stage-mark"><Cpu size={12} aria-hidden />Model service</span>}
      {agent && <span className="cp-agent-mark" title="Written by an agent"><Bot size={12} aria-hidden />Agent</span>}
      {!entry.builtIn && entry.stage && <span className={`cp-stage-mark${hasWaitingReview(entry.promotions) ? " is-waiting" : ""}`}>
        {stageLabel(entry.stage, entry.reviewedFor, entry.promotions)}
      </span>}
    </header>
    <p>{card.description}</p>
    <dl className="cp-card-facts">
      <dt>Role</dt><dd title={ROLE_HELP[card.role]}>{ROLE_HELP[card.role]}</dd>
      <dt>Method</dt><dd>{card.category}</dd>
      <dt>Version</dt><dd>{card.version}</dd>
      <dt>Author</dt><dd>{agent ? `Agent: ${author.name}` : author.name}{entry.builtIn ? ", built in" : ""}</dd>
      {isRemote && <><dt>Runtime</dt><dd>{entry.runtime === "remote-inference" ? "Model inference sidecar (server-side)" : "Forecast sidecar (server-side)"}</dd></>}
      {entry.stage && <><dt>Standing</dt><dd>{stageLabel(entry.stage, entry.reviewedFor, entry.promotions)}</dd></>}
      <dt>Learns</dt><dd>{card.learns ? "Yes, from what a member says about a tick" : "No"}</dd>
      <dt>Build</dt><dd><code title={entry.digest}>{entry.digest.slice(0, 19)}…</code></dd>
    </dl>
    {isRemote && <RemoteModelStatus canDownload={canCurate} runtime={entry.runtime} />}
    {!entry.builtIn && entry.id && entry.stage && <ComponentCuration
      componentId={entry.id}
      stage={entry.stage}
      reviewedFor={entry.reviewedFor ?? []}
      promotions={entry.promotions ?? []}
      canCurate={canCurate}
      requestReview={(id, payload) => composerApi.requestReview(id, payload)}
      decideReview={(id, promotionId, decision) => composerApi.decideReview(id, promotionId, decision)}
      onChanged={() => onRefresh?.(entry.id!)}
    />}
    <PortList label="Inputs" ports={card.inputs} />
    <PortList label="Outputs" ports={card.outputs} />
    {!isRemote && <div className="cp-source-bar">
      <details className="cp-source">
        <summary>Source <code>{entry.source.path}</code></summary>
        <pre><code>{entry.source.text}</code></pre>
      </details>
      <ExportSourceButton name={exportName} source={entry.source.text} />
    </div>}
  </article>;
}
