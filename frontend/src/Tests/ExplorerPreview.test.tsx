import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EChart } from "@/features/charts/EChart";
import { ExplorerHistoryChart } from "@/features/readings/ExplorerHistoryChart";
import ExplorerPreview from "@/features/readings/ExplorerPreview";
import { useReadingMonitoring } from "@/features/readings/useReadingMonitoring";
import { useStoredRange } from "@/features/readings/useStoredRange";
import { EMPTY_READING_HISTORY, ReadingHistoryCache, readingHistoryKey } from "@/domain/readings/readingHistoryCache";
import { buildNavigationIndex, type ExplorerNode } from "@/domain/system/navigationIndex";
import { createEmptySystem } from "@/domain/system/systemDocument";
import { SystemLiveTelemetry } from "@/domain/system/systemLiveTelemetry";
import type { LiveBatch, LiveValue } from "@/types/system-live";
import type { SystemDocument, SystemRuntime } from "@/types/system";
import type { ActiveService, ChartEvidence } from "@/types/monitoring";
import { alarm, noDetail } from "./support/fixtures/monitoring";
import { mqttConnection } from "./support/fixtures/system";

vi.mock("@/components/theme-provider", () => ({ useTheme: () => ({ resolvedTheme: "dark" }) }));
vi.mock("@/features/readings/useReadingMonitoring", () => ({ useReadingMonitoring: vi.fn() }));
vi.mock("@/features/readings/useStoredRange", async (importOriginal) => {
  const nothingStored = { history: undefined, overview: undefined, loading: false, error: "" };
  return { ...await importOriginal<typeof import("@/features/readings/useStoredRange")>(), useStoredRange: vi.fn(() => nothingStored) };
});
vi.mock("@/features/charts/EChart", () => ({
  EChart: vi.fn(({ accessibleDescription, resolvedTheme }: { accessibleDescription: string; resolvedTheme: string }) =>
    <div role="img" aria-label={accessibleDescription} data-theme={resolvedTheme} />),
}));

const NOW = Date.parse("2026-10-10T12:00:00Z");
const lastChartProps = () => {
  const calls = vi.mocked(EChart).mock.calls;
  return calls[calls.length - 1]![0];
};
const system: SystemDocument = {
  ...createEmptySystem(), label: "Test system",
  brokers: [mqttConnection({ id: "broker", label: "North building", host: "broker.test" })],
  devices: [{ id: "device", label: "Room sensor", kind: "sensor", broker_id: "broker" }],
  readings: [
    { id: "temperature", label: "Air temperature", topic: "site/room/temperature", value_type: "number", unit: "°C" },
    { id: "switch", label: "Window state", topic: "site/room/window", value_type: "boolean" },
    { id: "identifier", label: "Meter identity", topic: "site/room/identity", value_type: "identifier" },
  ].map((stream) => ({ ...stream, value_type: stream.value_type as "number" | "boolean" | "identifier", broker_id: "broker", device_id: "device", category: "Environment" })),
};
const index = buildNavigationIndex(system);
const node = (id: string) => index.nodes.get(index.objectKeys.get(id)![0]!)!;
const batch = (id = "temperature", value: LiveValue = 22): LiveBatch => ({
  mode: "live", revision: 3, sequence: 1, reset: false,
  brokers: [{ broker_id: "broker", state: "connected", message: "Connected", received_messages: 1, fresh_count: 1, retained_count: 0, fresh_received_at: new Date(NOW).toISOString(), rate_hz: 1 }],
  readings: [{ reading_id: id, value, received_at: new Date(NOW).toISOString(), is_retained: false, received_count: 1, fresh_count: 1, retained_count: 0, decode_errors: 0, fresh_received_at: new Date(NOW).toISOString(), rate_hz: 1, sequence: 1 }],
  samples: value === null ? [] : [{ sequence: 1, reading_id: id, received_at: new Date(NOW).toISOString(), value, is_retained: false }],
  limits: { max_samples: 8192, history_seconds: 7200, sample_interval_seconds: 1, lease_seconds: 45 },
});
function fixture(selected: ExplorerNode = node("temperature")) {
  const telemetry = new SystemLiveTelemetry();
  telemetry.configure(system, 3, "test-user", true);
  const onRename = vi.fn().mockResolvedValue(undefined);
  const onEdit = vi.fn();
  const props = { node: selected, index, document: system, telemetry, canEdit: true, saving: false, error: "", onRename, onEdit };
  return { telemetry, props };
}
const initialClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
beforeEach(() => {
  vi.spyOn(Date, "now").mockReturnValue(NOW);
  vi.mocked(EChart).mockClear();
  vi.mocked(useReadingMonitoring).mockReturnValue({ telemetry: [], evidence: [], anomalies: [], services: [], error: "" });
});

// The running monitor that watches the temperature reading.
const owner: ActiveService = {
  id: "selected", display_name: "Selected monitor", active: true,
  reading_ids: ["temperature"],
  operational_status: { stage: "operational", message_count: 1, processed_message_count: 1, is_stale: false },
};

function receive(telemetry: SystemLiveTelemetry, time: number, value: number, sequence: number) {
  const next = batch("temperature", value);
  next.sequence = sequence;
  next.samples[0]!.sequence = sequence;
  next.samples[0]!.received_at = new Date(time).toISOString();
  next.readings[0]!.sequence = sequence;
  next.readings[0]!.received_at = new Date(time).toISOString();
  telemetry.accept(next, false);
}

describe("workspace chart navigation and monitoring", () => {
  it("shows and updates the latest persisted numeric value without a preview connection", () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const { props } = fixture();
    const reading = system.readings[0]!;
    const historyCache = new ReadingHistoryCache("test-user");
    const key = readingHistoryKey(system.brokers[0], reading)!;
    historyCache.update(key, () => ({ data: { ...EMPTY_READING_HISTORY, loading: false,
      telemetry: [{ timestamp: new Date(NOW - 1000).toISOString(), value: 24 }],
    } }));
    const view = render(<ExplorerPreview {...props} historyCache={historyCache} />);
    expect(view.container.querySelector(".ex-history-latest strong")?.textContent).toBe("24 °C");
    expect(screen.queryByText("No value received yet")).toBeNull();
    const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
    const observed = screen.getByText(relative.format(-1, "second"), { selector: "time" });
    expect(observed.getAttribute("datetime")).toBe(new Date(NOW - 1000).toISOString());
    expect(observed.getAttribute("title")).toBeTruthy();
    vi.mocked(Date.now).mockReturnValue(NOW + 119_000);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(observed.textContent).toBe(relative.format(-2, "minute"));
    vi.mocked(Date.now).mockReturnValue(NOW);
    act(() => { vi.advanceTimersByTime(1000); });
    act(() => historyCache.update(key, entry => ({ ...entry, data: { ...entry.data,
      telemetry: [...entry.data.telemetry, { timestamp: new Date(NOW).toISOString(), value: 25 }],
    } })));
    expect(view.container.querySelector(".ex-history-latest strong")?.textContent).toBe("25 °C");
    expect(observed.textContent).toBe("just now");
    view.rerender(<ExplorerPreview {...props} node={node("switch")} historyCache={historyCache} />);
    expect(view.container.querySelector(".ex-history-latest strong")?.textContent).toBe("—");
  });
  it("fits the actual data span, renders a single point, and provides an overview", () => {
    const { telemetry, props } = fixture();
    receive(telemetry, NOW - 30_000, 20, 1);
    render(<ExplorerPreview {...props} />);
    expect(lastChartProps().option.xAxis).toMatchObject([{ min: NOW - 30_500, max: NOW - 29_500 }]);
    expect(lastChartProps().option.series).toMatchObject([{ showSymbol: true, itemStyle: { color: expect.any(String) }, emphasis: { disabled: true } }]);
    act(() => receive(telemetry, NOW, 22, 2));
    expect(lastChartProps().option.xAxis).toMatchObject([{ min: NOW - 30_000, max: NOW }]);
    expect(lastChartProps().option.dataZoom).toMatchObject([
      { type: "inside", zoomOnMouseWheel: "ctrl", moveOnMouseMove: true },
      { type: "slider", startValue: NOW - 30_000, endValue: NOW },
    ]);
  });

  it("holds a manually inspected range while new readings arrive, then resumes the full live span", () => {
    const { telemetry, props } = fixture();
    receive(telemetry, NOW - 30_000, 20, 1);
    receive(telemetry, NOW, 22, 2);
    render(<ExplorerPreview {...props} />);
    act(() => lastChartProps().onViewportChange?.(NOW - 20_000, NOW - 10_000));
    act(() => receive(telemetry, NOW + 1_000, 23, 3));
    expect(lastChartProps().option.dataZoom).toMatchObject([
      { startValue: NOW - 20_000, endValue: NOW - 10_000, rangeMode: ["value", "value"] },
      { startValue: NOW - 20_000, endValue: NOW - 10_000 },
    ]);
    expect(screen.getByRole("button", { name: "Reset zoom" }).hasAttribute("disabled")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
    expect(lastChartProps().option.dataZoom).toMatchObject([
      { startValue: NOW - 30_000, endValue: NOW + 1_000 },
      { startValue: NOW - 30_000, endValue: NOW + 1_000 },
    ]);
    expect(screen.getByRole("button", { name: "Reset zoom" }).hasAttribute("disabled")).toBe(true);
    act(() => receive(telemetry, NOW + 2_000, 24, 4));
    expect(lastChartProps().option.xAxis).toMatchObject([{ max: NOW + 2_000 }]);
  });

  it("supports keyboard navigation and resets inspection when the time window changes", () => {
    const { telemetry, props } = fixture();
    receive(telemetry, NOW - 90 * 60_000, 19, 0);
    receive(telemetry, NOW - 10 * 60_000, 20, 1);
    receive(telemetry, NOW - 30_000, 21, 2);
    receive(telemetry, NOW, 22, 3);
    render(<ExplorerPreview {...props} />);
    const navigation = screen.getByRole("group", { name: "Chart navigation" });
    fireEvent.keyDown(navigation, { key: "+" });
    expect(lastChartProps().option.dataZoom).toEqual(expect.arrayContaining([expect.objectContaining({ startValue: NOW - 450_000, endValue: NOW - 150_000 })]));
    fireEvent.keyDown(navigation, { key: "ArrowRight" });
    expect(lastChartProps().option.dataZoom).toEqual(expect.arrayContaining([expect.objectContaining({ startValue: NOW - 390_000, endValue: NOW - 90_000 })]));
    fireEvent.keyDown(navigation, { key: "Home" });
    expect(screen.getByRole("button", { name: "Reset zoom" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(screen.getByRole("button", { name: "Reset zoom" }).hasAttribute("disabled")).toBe(false);
    const ranges = screen.getByRole("group", { name: "Chart time range" });
    expect(within(ranges).getByRole("button", { name: "1h" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(within(ranges).getByRole("button", { name: "1d" }));
    expect(within(ranges).getByRole("button", { name: "1d" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("button", { name: "Reset zoom" }).hasAttribute("disabled")).toBe(true);
    expect(lastChartProps().option.xAxis).toMatchObject([{ min: NOW - 90 * 60_000, max: NOW }]);
    // The sample before the pause has no line to either side, so it carries a dot.
    expect(lastChartProps().option.series).toMatchObject([
      { data: [[NOW - 90 * 60_000, 19], [NOW - 50 * 60_000, null], [NOW - 10 * 60_000, 20], [NOW - 30_000, 21], [NOW, 22]] },
      { id: "history-dot:telemetry", type: "scatter", data: [[NOW - 90 * 60_000, 19]] },
    ]);
  });

  it("keeps inspection through renaming and resets it when the reading's input changes", () => {
    const { telemetry, props } = fixture();
    receive(telemetry, NOW - 30_000, 20, 1);
    receive(telemetry, NOW, 22, 2);
    const view = render(<ExplorerPreview {...props} />);
    act(() => lastChartProps().onViewportChange?.(NOW - 20_000, NOW - 10_000));
    const renamed = { ...system, readings: system.readings.map((stream) => stream.id === "temperature"
      ? { ...stream, label: "New name" } : stream) };
    view.rerender(<ExplorerPreview {...props} document={renamed} />);
    expect(screen.getByRole("button", { name: "Reset zoom" }).hasAttribute("disabled")).toBe(false);
    const changedInput = { ...renamed, readings: renamed.readings.map((stream) => stream.id === "temperature"
      ? { ...stream, topic: "site/other/temperature" } : stream) };
    view.rerender(<ExplorerPreview {...props} document={changedInput} />);
    expect(screen.getByRole("button", { name: "Reset zoom" }).hasAttribute("disabled")).toBe(true);
  });

  it("isolates evidence and corroborated alarm events to the monitor that owns the reading", () => {
    const time = new Date(NOW).toISOString();
    const otherTime = new Date(NOW - 1000).toISOString();
    const evidence = (id: string, timestamp: string): ChartEvidence => ({ ...noDetail(), monitor_id: id, created: timestamp, timestamp, sequence_number: 1,
      input_timestamps: { temperature: timestamp }, reading_ids: ["temperature"], strategy: "adaptive_stream", anomaly_score: 4, threshold: 3, alarm: true, restarted_martingale: null });
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [owner],
      telemetry: [{ timestamp: time, value: 22 }, { timestamp: otherTime, value: 21 }], evidence: [evidence("selected", time), evidence("other", otherTime)],
      anomalies: [time, otherTime].map((timestamp, index) => alarm({ alarm_id: `event-${index}`, reading_ids: ["temperature"], timestamp, value: .01 })),
    });
    render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} />);
    const option = lastChartProps().option;
    const series = option.series as Array<{ id?: string; markPoint?: { data: unknown[] } }>;
    expect(series[0]).toMatchObject({ data: [[NOW - 1000, 21], [NOW, 22]] });
    expect(series.some(item => item.id === "adaptive-score:selected")).toBe(true);
    expect(series.some(item => item.id === "adaptive-score:other")).toBe(false);
    expect(series[0]?.markPoint?.data).toHaveLength(2); // The event and the latest value.
    expect(screen.getByRole("button", { name: "Reset zoom" })).toBeTruthy();
  });

  it("leaves a deleted monitor's scores out once no monitor watches the reading", () => {
    const time = new Date(NOW).toISOString();
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [], anomalies: [],
      telemetry: [{ timestamp: time, value: 22 }],
      evidence: [{ ...noDetail(), monitor_id: "deleted", created: time, timestamp: time, sequence_number: 1, input_timestamps: { temperature: time },
        reading_ids: ["temperature"], strategy: "adaptive_stream", anomaly_score: 4, threshold: 3, alarm: true, restarted_martingale: null }],
    });
    render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} />);
    const series = lastChartProps().option.series as Array<{ id?: string }>;
    expect(series.some(item => item.id === "adaptive-score:deleted")).toBe(false);
    expect(lastChartProps().option.grid).toHaveLength(1);
  });

  it("draws stored history before collected values, and asks for the chosen span and inspected window", () => {
    const day = 86_400_000;
    const stored = [{ timestamp: new Date(NOW - 3 * day).toISOString(), value: 10 }, { timestamp: new Date(NOW - 60_000).toISOString(), value: 11 }];
    const history = { representation: "raw" as const, points: stored, interval_ms: 0, sample_count: 2,
      extent: [stored[0]!.timestamp, stored[1]!.timestamp] as [string, string] };
    vi.mocked(useStoredRange).mockReturnValue({ history, overview: history, loading: false, error: "" });
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [], evidence: [], anomalies: [],
      telemetry: [{ timestamp: new Date(NOW - 60_000).toISOString(), value: 99 }, { timestamp: new Date(NOW).toISOString(), value: 12 }] });
    render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} />);
    const binding = { readingId: "temperature" };
    expect(useStoredRange).toHaveBeenLastCalledWith(binding, 3_600_000, undefined, { mode: "auto" }, 100);
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    expect(useStoredRange).toHaveBeenLastCalledWith(binding, undefined, undefined, { mode: "auto" }, 100);
    expect(lastChartProps().option.series).toMatchObject([{ data: [[NOW - 3 * day, 10], [NOW - 60_000, 11], [NOW, 12]] }]);
    act(() => lastChartProps().onViewportChange?.(NOW - 2 * day, NOW - day));
    expect(useStoredRange).toHaveBeenLastCalledWith(binding, undefined, expect.objectContaining({ startMs: NOW - 2 * day, endMs: NOW - day }), { mode: "auto" }, 100);
    vi.mocked(useStoredRange).mockReturnValue({ history: undefined, overview: undefined, loading: false, error: "" });
  });

  it("headlines a failed history load instead of saying it waits for values", () => {
    const binding = { broker_id: "broker", policy: { mode: "sample" as const, interval_seconds: 10 } };
    const failed = "History could not be updated. Retrying automatically.";
    vi.mocked(useStoredRange).mockReturnValue({ history: undefined, overview: undefined, loading: false, error: failed });
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [], evidence: [], anomalies: [], telemetry: [] });
    render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} binding={binding} />);
    expect(screen.queryByText("Waiting for recorded values")).toBeNull();
    expect(screen.getAllByText(failed)).toHaveLength(1);
    vi.mocked(useStoredRange).mockReturnValue({ history: undefined, overview: undefined, loading: false, error: "" });
  });

  it("keeps the chosen range when another reading is opened, but not its zoom", () => {
    const historyCache = new ReadingHistoryCache("range-user");
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [], evidence: [], anomalies: [],
      telemetry: [{ timestamp: new Date(NOW).toISOString(), value: 1 }] });
    const chart = (reading: number) => <ExplorerHistoryChart key={reading} stream={system.readings[reading]!} connection={system.brokers[0]} historyCache={historyCache} />;
    const view = render(chart(0));
    fireEvent.click(screen.getByRole("button", { name: "7d" }));
    act(() => lastChartProps().onViewportChange?.(NOW - 2 * 86_400_000, NOW - 86_400_000));
    view.rerender(chart(1));
    expect(screen.getByRole("button", { name: "7d" }).getAttribute("aria-pressed")).toBe("true");
    expect(useStoredRange).toHaveBeenLastCalledWith({ readingId: "temperature" }, 7 * 86_400_000, undefined, { mode: "raw" }, 100);
  });

  it("keeps collected values of a reading that went quiet before the range, and extends the live end past the overview", () => {
    const empty = { representation: "raw" as const, points: [], interval_ms: 0, sample_count: 0, extent: null };
    vi.mocked(useStoredRange).mockReturnValue({ history: empty, overview: empty, loading: false, error: "" });
    const collected = [{ timestamp: new Date(NOW - 2 * 3_600_000).toISOString(), value: 5 }, { timestamp: new Date(NOW - 3_590_000).toISOString(), value: 6 }];
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [], evidence: [], anomalies: [], telemetry: collected });
    const { unmount } = render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} />);
    expect(lastChartProps().option.series).toMatchObject([{ data: [[NOW - 2 * 3_600_000, 5], [NOW - 3_590_000, 6]] }]);
    unmount();

    const stored = [{ timestamp: new Date(NOW - 120_000).toISOString(), value: 10 }, { timestamp: new Date(NOW - 60_000).toISOString(), value: 11 }];
    const history = { representation: "raw" as const, points: stored, interval_ms: 0, sample_count: 2,
      extent: [stored[0]!.timestamp, stored[1]!.timestamp] as [string, string] };
    vi.mocked(useStoredRange).mockReturnValue({ history, overview: history, loading: false, error: "" });
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [], evidence: [], anomalies: [],
      telemetry: [{ timestamp: new Date(NOW).toISOString(), value: 12 }] });
    render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} />);
    const axis = (lastChartProps().option.xAxis as Array<{ max?: number }>)[0]!;
    expect(axis.max).toBeGreaterThanOrEqual(NOW);
    vi.mocked(useStoredRange).mockReturnValue({ history: undefined, overview: undefined, loading: false, error: "" });
  });

  it("shows the window's detector results beside means and keeps the overview while a zoomed window loads", () => {
    const minute = 60_000;
    const mean = (start: number, value: number) => ({ timestamp: new Date(start + minute / 2).toISOString(), value,
      minimum: value - 1, maximum: value + 1, count: 60, start: new Date(start).toISOString(), end: new Date(start + minute).toISOString() });
    const overview = { representation: "mean" as const, interval_ms: minute, sample_count: 600,
      points: Array.from({ length: 10 }, (_, index) => mean(NOW - (10 - index) * minute, 20 + index)),
      extent: [new Date(NOW - 10 * minute).toISOString(), new Date(NOW).toISOString()] as [string, string] };
    vi.mocked(useStoredRange).mockImplementation((_binding, _span, inspected) => inspected
      ? { history: undefined, overview, loading: true, error: "" } : { history: overview, overview, loading: false, error: "" });
    const score = (time: number, value: number): ChartEvidence => ({
      ...noDetail(), monitor_id: "selected", sequence_number: time, timestamp: new Date(time).toISOString(), created: new Date(time).toISOString(),
      reading_ids: ["temperature"], input_timestamps: { temperature: new Date(time).toISOString() },
      strategy: "adaptive_stream", anomaly_score: value, threshold: 2, alarm: false, restarted_martingale: null,
    });
    // The monitor holds only the newest sample; the means stand for every earlier one.
    vi.mocked(useReadingMonitoring).mockReturnValue({ binding: { readingId: "temperature" }, error: "", services: [owner], anomalies: [],
      telemetry: [{ timestamp: new Date(NOW).toISOString(), value: 30 }],
      evidence: [score(NOW - 9 * minute, 1), score(NOW - 5 * minute, 1.5), score(NOW, 1.2)] });
    render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} />);
    const series = (id: string) => (lastChartProps().option.series as Array<{ id?: string; data: Array<{ value: number[]; summary?: unknown }> }>)
      .find(item => item.id === id)!;
    // Each score as a share of its threshold of 2.
    expect(series("adaptive-score:selected").data.map(point => point.value)).toEqual([[NOW - 9 * minute, 0.5], [NOW - 5 * minute, 0.75], [NOW, 0.6]]);

    act(() => lastChartProps().onViewportChange?.(NOW - 8 * minute, NOW - 4 * minute));
    expect(useStoredRange).toHaveBeenLastCalledWith({ readingId: "temperature" }, 3_600_000,
      expect.objectContaining({ startMs: NOW - 8 * minute, endMs: NOW - 4 * minute }), { mode: "auto" }, 100);
    expect(series("telemetry").data.filter(point => point.summary)).toHaveLength(12);
    expect(screen.getByText("Loading history…")).toBeTruthy();
    expect(screen.queryByText("No values in selected range")).toBeNull();
    vi.mocked(useStoredRange).mockReset();
    vi.mocked(useStoredRange).mockReturnValue({ history: undefined, overview: undefined, loading: false, error: "" });
  });

  it("isolates simultaneous monitor alarms by their persisted service IDs", () => {
    const timestamp = new Date(NOW).toISOString();
    vi.mocked(useReadingMonitoring).mockReturnValue({
      binding: { readingId: "temperature" },
      error: "", services: [owner], evidence: [],
      telemetry: [{ timestamp, value: 22 }],
      anomalies: ["selected", "other"].map(monitor_id => alarm({
        alarm_id: `event-${monitor_id}`, monitor_id, reading_ids: ["temperature"], timestamp, value: .01,
      })),
    });
    render(<ExplorerHistoryChart stream={system.readings[0]!} connection={system.brokers[0]} />);
    const series = lastChartProps().option.series as Array<{ markPoint?: { data: unknown[] } }>;
    expect(series[0]?.markPoint?.data).toHaveLength(2); // The event and the latest value.
    expect(series[0]?.markPoint?.data).toEqual(expect.arrayContaining([
      expect.objectContaining({ name: "1 anomaly event" }),
    ]));
  });

  it("adds aligned monitoring scores, changing thresholds, and pending scores without moving the viewport", () => {
    const { props } = fixture();
    const service: ActiveService = {
      id: "monitor", display_name: "Test monitor", active: true,
      reading_ids: ["temperature"],
      operational_status: { stage: "operational", message_count: 3, processed_message_count: 3, is_stale: false },
    };
    const history = {
      binding: { readingId: "temperature" }, error: "", anomalies: [], services: [service], evidence: [] as ChartEvidence[],
      telemetry: [NOW - 20_000, NOW - 10_000, NOW].map((time, value) => ({ timestamp: new Date(time).toISOString(), value: 20 + value })),
    };
    vi.mocked(useReadingMonitoring).mockReturnValue(history);
    const view = render(<ExplorerPreview {...props} />);
    expect(screen.getByText("Awaiting first score")).toBeTruthy();
    expect(lastChartProps().option.grid).toHaveLength(1);
    act(() => lastChartProps().onViewportChange?.(NOW - 15_000, NOW - 5_000));
    const score = (time: number, value: number, threshold: number, sequence: number): ChartEvidence => ({
      ...noDetail(), monitor_id: "monitor", sequence_number: sequence, timestamp: new Date(time).toISOString(), created: new Date(time).toISOString(),
      reading_ids: ["temperature"], input_timestamps: { temperature: new Date(time).toISOString() },
      strategy: "adaptive_stream", anomaly_score: value, threshold, alarm: value > threshold, restarted_martingale: null,
    });
    vi.mocked(useReadingMonitoring).mockReturnValue({ ...history, evidence: [score(NOW - 20_000, 1, 2, 1), score(NOW - 10_000, 3, 2.5, 2)] });
    view.rerender(<ExplorerPreview {...props} />);
    expect(lastChartProps().option.grid).toHaveLength(2);
    expect(lastChartProps().option.series).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: "adaptive-score:monitor", data: [
        // Each score against the threshold it was scored with, so a changing threshold is one flat rule at 1.
        expect.objectContaining({ value: [NOW - 20_000, 0.5], observation: expect.objectContaining({ threshold: 2, sequenceNumber: 1 }) }),
        expect.objectContaining({ value: [NOW - 10_000, 1.2], observation: expect.objectContaining({ threshold: 2.5, sequenceNumber: 2 }) }),
      ],
        showSymbol: false, symbol: "none" }),
      expect.objectContaining({ id: "threshold:adaptive-score:monitor", markLine: expect.objectContaining({ data: [{ yAxis: 1 }] }) }),
      expect.objectContaining({ id: "excursion:alarm:adaptive-score:monitor" }),
      expect.objectContaining({ id: "pending-telemetry", data: [[NOW, 22]] }),
    ]));
    // The one alarmed result is marked by a rule where it alarmed.
    expect(lastChartProps().option.series).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: "adaptive-score:monitor", markLine: expect.objectContaining({
        data: [expect.objectContaining({ xAxis: NOW - 10_000 })] }) }),
    ]));
    expect(lastChartProps().option.dataZoom).toEqual(expect.arrayContaining([expect.objectContaining({ startValue: NOW - 15_000, endValue: NOW - 5_000 })]));
    expect(screen.getByText(/score 3, threshold 2\.5/)).toBeTruthy();
    expect(screen.getByText(/1 awaiting score/)).toBeTruthy();
  });
});
afterEach(() => {
  vi.useRealTimers();
  if (initialClipboard) Object.defineProperty(navigator, "clipboard", initialClipboard);
  else Reflect.deleteProperty(navigator, "clipboard");
});

describe("explorer selected-object preview", () => {
  it("shows broker connection metadata and generic entity definitions from the catalogue", () => {
    const broker = fixture(node("broker"));
    const view = render(<ExplorerPreview {...broker.props} />);
    expect(screen.getByText("broker.test:1883")).toBeTruthy();
    expect(screen.getByText("MQTT · TCP")).toBeTruthy();
    expect(screen.getByText("TLS").nextElementSibling?.textContent).toBe("Disabled");
    const entity = fixture(node("device"));
    view.rerender(<ExplorerPreview {...entity.props} />);
    expect(screen.getByText("Kind").nextElementSibling?.textContent).toBe("sensor");
    expect(screen.getByText("Brokers").nextElementSibling?.textContent).toBe("North building");
    expect(screen.queryByText(/temporary preview/)).toBeNull();
  });

  it("shows the configured hierarchy and exact binding without fabricated values or history", () => {
    const { props } = fixture();
    render(<ExplorerPreview {...props} />);
    expect(screen.getByText(/No value received yet/)).toBeTruthy();
    expect(screen.getByText("Waiting for live values")).toBeTruthy();
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.queryByRole("navigation", { name: "Catalogue ancestry" })).toBeNull();
    expect(screen.getByText("Broker").nextElementSibling?.textContent).toBe("North building");
    expect(screen.queryByText("Part of")).toBeNull();
    expect(screen.getByText("site/room/temperature")).toBeTruthy();
    expect(screen.queryByText("broker.test")).toBeNull();
  });

  it("names the broker and the devices above a reading's parent once, without repeating its path", () => {
    const nested: SystemDocument = { ...system,
      devices: [{ id: "box", label: "Gateway 1", kind: "gateway", broker_id: "broker" },
        { id: "device", label: "Charger 1", kind: "charger", broker_id: "broker", parent_id: "box" }],
      readings: [{ ...system.readings[0]!, label: "currentAc", topic: "device/evCharger/0/currentAc" }] };
    const nestedIndex = buildNavigationIndex(nested);
    const selected = nestedIndex.nodes.get(nestedIndex.objectKeys.get("temperature")![0]!)!;
    const { props } = fixture(selected);
    const view = render(<ExplorerPreview {...props} index={nestedIndex} document={nested} />);
    expect(view.container.querySelector(".ex-preview-parent")?.textContent).toBe("Charger 1");
    expect(screen.getByText("Broker").nextElementSibling?.textContent).toBe("North building");
    expect(screen.getByText("Part of").nextElementSibling?.textContent).toBe("Gateway 1");
    expect(screen.getAllByText(/Charger 1/)).toHaveLength(1);
    expect(screen.getByText("device/evCharger/0/currentAc")).toBeTruthy();
  });

  it("plots only received samples with the active dark theme and responds to telemetry updates", () => {
    const { telemetry, props } = fixture();
    telemetry.accept(batch(), false);
    const view = render(<ExplorerPreview {...props} />);
    expect(screen.getByRole("img").getAttribute("data-theme")).toBe("dark");
    expect(view.container.querySelector(".ex-history-latest strong")?.textContent).toBe("22 °C");
    const first = lastChartProps();
    expect(first.option.backgroundColor).toBe("transparent");
    expect(first.option.series).toMatchObject([{ data: [[NOW, 22]] }]);
    act(() => {
      const next = batch("temperature", 26);
      next.sequence = 2;
      next.readings[0]!.sequence = 2;
      next.readings[0]!.fresh_count = 2;
      next.samples[0]!.sequence = 2;
      telemetry.accept(next, false);
    });
    expect(view.container.querySelector(".ex-history-latest strong")?.textContent).toBe("26 °C");
    expect(lastChartProps().option.series).toMatchObject([{ data: [[NOW, 26]] }]);
  });

  it("opens old recorded history without a temporary live connection, and says when its broker fails", () => {
    const { props } = fixture();
    const binding = { broker_id: "broker", policy: { mode: "sample" as const, interval_seconds: 10 } };
    const runtime: SystemRuntime = { mode: "collection", message: "", bindings: { temperature: binding },
      collection: { status: "applied" }, ingress: { sources: { broker: { state: "connected" } } } };
    const historical = [{ timestamp: new Date(NOW - 3_600_000).toISOString(), value: 20 },
      { timestamp: new Date(NOW - 3_590_000).toISOString(), value: 22 }];
    vi.mocked(useReadingMonitoring).mockReturnValue({ telemetry: historical, evidence: [], anomalies: [], services: [], error: "" });
    const view = render(<ExplorerPreview {...props} runtime={runtime} />);
    expect(screen.queryByText("No live connection")).toBeNull();
    expect(lastChartProps().option.series).toMatchObject([{ data: [[NOW - 3_600_000, 20], [NOW - 3_590_000, 22]] }]);
    view.rerender(<ExplorerPreview {...props} runtime={{ ...runtime, ingress: { sources: { broker: { state: "error", message: "Broker unavailable." } } } }} />);
    expect(screen.getByRole("alert").textContent).toBe("Broker unavailable.");
    expect(lastChartProps().option.series).toMatchObject([{ data: [[NOW - 3_600_000, 20], [NOW - 3_590_000, 22]] }]);
  });

  it("shows the reading's circle and names it, and dates the last value once values stop arriving", () => {
    const { props } = fixture();
    const recorded = { mode: "collection" as const, message: "", collection: { status: "applied" },
      latest_readings: { temperature: { value: 1234.5, received_at: new Date(NOW - 12 * 60_000).toISOString(), is_snapshot: false } } };
    const receiving = { tone: "live" as const, filled: true, summary: "Receiving", label: "Receiving data (last 2 minutes)" };
    const view = render(<ExplorerPreview {...props} runtime={recorded} readingState={receiving} />);
    const latest = () => view.container.querySelector(".ex-history-latest")!;
    expect(view.container.querySelector(".ex-preview-title-row .source-dot")?.hasAttribute("data-filled")).toBe(true);
    expect(screen.getByRole("status").textContent).toBe("Receiving");
    expect(screen.queryByText("Receiving", { selector: ".ex-preview-state" })).toBeNull();
    expect(latest().classList.contains("is-stale")).toBe(false);
    view.rerender(<ExplorerPreview {...props} runtime={recorded}
      readingState={{ tone: "live", filled: false, summary: "Waiting", label: "Waiting for fresh data" }} />);
    expect(view.container.querySelector(".ex-preview-title-row .source-dot")?.hasAttribute("data-filled")).toBe(false);
    expect(screen.getByText("Waiting", { selector: ".ex-preview-state" })).toBeTruthy();
    expect(latest().classList.contains("is-stale")).toBe(true);
    expect(latest().textContent).toContain("Last value 12 minutes ago");
    expect(view.container.querySelector(".ex-preview-feed.is-stale")).not.toBeNull();
  });

  it("uses a step chart for booleans and leaves identifiers as readable text", () => {
    const boolean = fixture(node("switch"));
    boolean.telemetry.accept(batch("switch", false), false);
    const view = render(<ExplorerPreview {...boolean.props} />);
    expect(screen.getByText("false")).toBeTruthy();
    expect(lastChartProps().option.series).toMatchObject([{ step: "end", data: [[NOW, 0]] }]);
    const text = fixture(node("identifier"));
    text.telemetry.accept(batch("identifier", "Meter north"), false);
    view.rerender(<ExplorerPreview {...text.props} />);
    expect(screen.getByText("Meter north")).toBeTruthy();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("shows a selected broker's blocked reason and real catalogue counts", () => {
    const { telemetry, props } = fixture(node("broker"));
    const unavailable = batch();
    unavailable.brokers[0]!.state = "blocked";
    unavailable.brokers[0]!.message = "Broker access is not configured.";
    unavailable.readings = [];
    unavailable.samples = [];
    telemetry.accept(unavailable, false);
    render(<ExplorerPreview {...props} />);
    expect(screen.getByRole("status").textContent).toContain("Unavailable");
    expect(screen.getByRole("alert").textContent).toBe("Broker access is not configured.");
    expect(screen.getByText("Readings").nextElementSibling?.textContent).toBe("3");
    expect(screen.getByText("MQTT topics").nextElementSibling?.textContent).toBe("3");
  });

  it("replaces a stale reconnecting broker badge when its attempt times out", async () => {
    vi.useFakeTimers();
    const pending = batch();
    pending.brokers[0]!.state = "reconnecting";
    pending.brokers[0]!.message = "Retrying the broker connection.";
    const lease = { view_id: "test-lease", expires_in_seconds: 45, measurements: pending };
    const api = {
      create: vi.fn().mockResolvedValue(lease),
      renew: vi.fn().mockResolvedValue(lease),
      read: vi.fn().mockResolvedValue(pending),
      release: vi.fn().mockResolvedValue(undefined),
    };
    const telemetry = new SystemLiveTelemetry(api);
    telemetry.configure(system, 3, "test-user", true);
    const { props } = fixture(node("broker"));
    render(<ExplorerPreview {...props} telemetry={telemetry} />);
    await act(async () => {
      await telemetry.start();
    });
    expect(screen.getByRole("status").textContent).toContain("Reconnecting");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20000);
    });
    expect(screen.getByRole("status").textContent).toContain("Unavailable");
    expect(screen.getByText("Broker connection")).toBeTruthy();
    expect(screen.queryByText("Reconnecting")).toBeNull();
    expect(screen.getByRole("alert").textContent).toContain("network or VPN access");
    expect(api.release).toHaveBeenCalledWith("test-lease");
    act(() => telemetry.stop());
  });

  it("renames the actual stream on Enter or blur and routes structure edits to its stable identity", async () => {
    const { props } = fixture();
    render(<ExplorerPreview {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "Rename reading" }));
    const input = screen.getByRole("textbox", { name: "Rename reading" });
    fireEvent.change(input, { target: { value: "  Room temperature  " } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.blur(input);
    await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
    expect(props.onRename).toHaveBeenCalledExactlyOnceWith("stream", "temperature", "Room temperature");
    fireEvent.click(screen.getByRole("button", { name: "Edit structure" }));
    expect(props.onEdit).toHaveBeenCalledExactlyOnceWith("stream", "temperature");
  });

  it("shows read-only members a plain name without editing hints", () => {
    const { props } = fixture();
    render(<ExplorerPreview {...props} canEdit={false} />);
    expect(screen.getByRole("heading", { name: "Air temperature" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Rename/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Edit structure" })).toBeNull();
    expect(screen.queryByText(/editor can/i)).toBeNull();
  });

  it("keeps virtual path nodes read-only and exposes only their relative path", () => {
    const branch = Array.from(index.nodes.values()).find((item) => item.kind === "topic" && item.topic === "site")!;
    const { props } = fixture(branch);
    render(<ExplorerPreview {...props} />);
    expect(screen.queryByRole("button", { name: /Rename/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Edit structure" })).toBeNull();
    expect(screen.getByRole("button", { name: "Copy topic path" })).toBeTruthy();
  });

  it("reports clipboard failure and clears it after a successful retry", async () => {
    const writeText = vi.fn().mockRejectedValueOnce(new Error("Denied")).mockResolvedValueOnce(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    const { props } = fixture();
    render(<ExplorerPreview {...props} />);
    const copy = screen.getByRole("button", { name: "Copy mqtt topic" });
    fireEvent.click(copy);
    expect((await screen.findByRole("alert")).textContent).toContain("Could not copy");
    fireEvent.click(copy);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(screen.getByText("Copied.")).toBeTruthy();
    expect(writeText).toHaveBeenLastCalledWith("site/room/temperature");
  });
});
