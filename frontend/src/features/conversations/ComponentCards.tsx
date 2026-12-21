import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, Bot, Cpu, Puzzle, TriangleAlert } from "lucide-react";
import { useAuth } from "@/auth/AuthContext";
import { getErrorMessage } from "@/lib/errors";
import { epochMilliseconds } from "@/lib/timestamps";
import { getLocalTimeZone } from "@/lib/locale";
import type { LibraryComponentView, ReplayView } from "@/types/api.generated";
import { ChartKey } from "../charts/ChartKey";
import { EChart } from "../charts/EChart";
import { useChartColors } from "../charts/use-chart-colors";
import { ComponentCuration, ExportSourceButton } from "../composer/ComponentCuration";
import { datasetChartOption } from "../dojo/dojo-chart";
import { formatInstant } from "../dojo/model";
import { libraryApi } from "./api";
import { envelope, firedLine, fuelLine, reachLine, readCard, STAGES, ticksLine, type CardLine } from "./component-model";

const timeZone = getLocalTimeZone();
const FIRED_LISTED = 5;

type Found<T> = { key: string; value?: T; error?: string };

function settle<T>(key: string, loading: Promise<T>, controller: AbortController, set: (found: Found<T>) => void) {
  void loading.then(
    value => set({ key, value }),
    reason => { if (!controller.signal.aborted) set({ key, error: getErrorMessage(reason) }); },
  );
  return () => controller.abort();
}

function Lines({ label, lines }: { label: string; lines: CardLine[] }) {
  if (!lines.length) return null;
  return <div className="chat-component-lines">
    <h4>{label}</h4>
    <ul>{lines.map((line, index) => <li key={index}>
      <code>{line.name}</code>{line.detail && <span className="chat-muted"> {line.detail}</span>}
      {line.description && <span>: {line.description}</span>}
    </li>)}</ul>
  </div>;
}

function Authorship({ component }: { component: LibraryComponentView }) {
  if (component.written_by !== "agent") return <span>Written by {component.author_name}</span>;
  return <span className="chat-component-agent"><Bot size={13} aria-hidden="true" />Written by an agent ({component.author_name})</span>;
}

/** Who wrote a version and how far it got, from the library's own record rather than the component's card. */
function Standing({ component }: { component: LibraryComponentView }) {
  return <>
    <Authorship component={component} />
    <span>{STAGES[component.stage]}</span>
    {component.role && <span>Role: {component.role}</span>}
  </>;
}

/** A component an agent wrote, as its card describes it, with the source and the compiler's messages one tap away. */
export function ComponentCard({ id }: { id: string }) {
  const { can } = useAuth();
  const [found, setFound] = useState<Found<LibraryComponentView>>();
  useEffect(() => {
    const controller = new AbortController();
    return settle(id, libraryApi.read(id, controller.signal), controller, setFound);
  }, [id]);
  const reload = useCallback(async () => {
    try {
      const value = await libraryApi.read(id);
      setFound({ key: id, value });
    } catch (reason) {
      setFound({ key: id, error: getErrorMessage(reason) });
    }
  }, [id]);
  const shown = found?.key === id ? found : undefined;
  const component = shown?.value;
  const card = component ? readCard(component.card) : null;
  const heading = useId();
  const canCurate = can("manage_monitors");
  return <section className="chat-component" aria-labelledby={heading} aria-busy={!shown}>
    <header>
      <Puzzle size={16} aria-hidden="true" />
      <h3 id={heading}>Component: {card?.title || component?.name || "loading"}</h3>
      {component && <span className="chat-muted">{component.name} v{component.version}</span>}
    </header>
    {shown?.error && <p className="chat-error" role="status">{shown.error}</p>}
    {component && <>
      <p className="chat-component-meta"><Standing component={component} /></p>
      {component.build_state === "failed" && <p className="chat-error" role="status">
        <TriangleAlert size={14} aria-hidden="true" /><span>{component.written_by === "agent"
          ? "It did not build. The agent reads the compiler's messages and writes the next version."
          : "It did not build. The compiler's messages are below."}</span>
      </p>}
      {card?.description && <p className="chat-component-description">{card.description}</p>}
      {card && <><Lines label="Inputs" lines={card.inputs} /><Lines label="Outputs" lines={card.outputs} />
        <Lines label="Settings" lines={card.settings} /></>}
      {component.build_state === "built" && <ComponentCuration
        componentId={component.id}
        stage={component.stage}
        reviewedFor={component.reviewed_for}
        promotions={component.promotions}
        canCurate={canCurate}
        requestReview={(componentId, payload) => libraryApi.requestReview(componentId, payload)}
        decideReview={(componentId, promotionId, decision) => libraryApi.decideReview(componentId, promotionId, decision)}
        onChanged={reload}
      />}
      <div className="chat-component-actions">
        {component.build_state === "built" && <Link
          className="chat-component-action"
          to={`/designs?component=${encodeURIComponent(component.id)}`}
        >
          <span>Open in composer</span>
          <ArrowUpRight size={13} aria-hidden="true" />
        </Link>}
        <ExportSourceButton name={component.name} source={component.source} className="chat-component-action" />
      </div>
      <details className="chat-component-source">
        <summary>Source (src/lib.rs)</summary>
        <pre>{component.source}</pre>
      </details>
      {component.build_log && <details className="chat-component-source">
        <summary>Build messages</summary>
        <pre>{component.build_log}</pre>
      </details>}
      <p className="chat-muted">{reachLine(component)}</p>
    </>}
  </section>;
}

/** Where a replay fired, its values and the fuel each tick burned, or the tick it stopped at. */
export function ReplayCard({ componentId, replayId }: { componentId: string; replayId: string }) {
  const key = JSON.stringify([componentId, replayId]);
  const [found, setFound] = useState<Found<[LibraryComponentView, ReplayView]>>();
  useEffect(() => {
    const controller = new AbortController();
    return settle(JSON.stringify([componentId, replayId]), Promise.all([libraryApi.read(componentId, controller.signal),
      libraryApi.replay(componentId, replayId, controller.signal)]), controller, setFound);
  }, [componentId, replayId]);
  const shown = found?.key === key ? found : undefined;
  const [component, replay] = shown?.value ?? [];
  const title = (component && readCard(component.card)?.title) || component?.name || "loading";
  const heading = useId();
  return <section className="chat-component" aria-labelledby={heading} aria-busy={!shown}>
    <header>
      <Cpu size={16} aria-hidden="true" />
      <h3 id={heading}>Replay of {title}</h3>
      {component && <span className="chat-muted">{component.name} v{component.version}</span>}
    </header>
    {shown?.error && <p className="chat-error" role="status">{shown.error}</p>}
    {component && <p className="chat-component-meta"><Standing component={component} /></p>}
    {replay && <ReplayBody replay={replay} />}
  </section>;
}

function ReplayBody({ replay }: { replay: ReplayView }) {
  const { resolvedTheme, colors } = useChartColors();
  const { summary } = replay;
  const fired = summary.fired;
  const listed = fired.slice(0, FIRED_LISTED);
  const values = useMemo(() => datasetChartOption({
    series: [...Object.entries(summary.inputs).map(([port, buckets]) => ({ id: `in:${port}`, name: `In ${port}`, unit: null, points: envelope(buckets) })),
      ...Object.entries(summary.outputs).map(([port, buckets]) => ({ id: `out:${port}`, name: `Out ${port}`, unit: "output", points: envelope(buckets) }))],
    labels: [],
    alarms: fired.length ? [{ id: "fired", name: "Fired", times: fired.map(item => item.time) }] : [],
    colors, timeZone,
  }), [summary, fired, colors]);
  const fuel = summary.fuel;
  const fuelChart = useMemo(() => fuel && datasetChartOption({
    series: [{ id: "fuel", name: "Most fuel a tick burned", unit: "fuel", points: fuel.series.map(([time, used]) => [time, used] as [number, number]) }],
    labels: [], colors, timeZone,
  }), [fuel, colors]);
  return <>
    <p className="chat-component-meta">
      <span>{ticksLine(replay.ticks)} from {formatInstant(epochMilliseconds(replay.start))} to {formatInstant(epochMilliseconds(replay.end))}</span>
      <span>{replay.passed ? "Ran every tick" : "Stopped with a failure"}</span>
    </p>
    {replay.failure && <p className="chat-error" role="status">
      <TriangleAlert size={14} aria-hidden="true" />
      <span>{replay.failure.tick != null ? `At tick ${replay.failure.tick}` : "Before the first tick"}
        {replay.failure.time != null ? ` (${formatInstant(replay.failure.time)})` : ""}: {replay.failure.reason}</span>
    </p>}
    <p>{firedLine(summary.fired_count)}</p>
    {fired.length > 0 && <ul className="chat-component-fired" aria-label="Where it fired">
      {listed.map((item, index) => <li key={index}>
        {formatInstant(item.time)} <code>{item.port}</code>{item.reason && <span>: {item.reason}</span>}
      </li>)}
      {summary.fired_count > listed.length && <li className="chat-muted">and {summary.fired_count - listed.length} more</li>}
    </ul>}
    <EChart option={values} resolvedTheme={resolvedTheme} className={fired.length ? "chat-replay-chart chat-replay-chart--fired" : "chat-replay-chart"}
      accessibleDescription="The replayed values, what the component gave and where it fired" />
    {fired.length > 0 && <ChartKey entries={[{ kind: "alarm-bar", label: summary.fired_count > fired.length
      ? `Fired (the first ${fired.length})` : "Fired", color: colors.alarmBoundary }]} />}
    {fuel && fuelChart && <>
      <p>{fuelLine(fuel)}</p>
      <EChart option={fuelChart} resolvedTheme={resolvedTheme} className="chat-replay-chart chat-replay-chart--fuel"
        accessibleDescription="The most fuel a tick burned over the replay" />
    </>}
  </>;
}
