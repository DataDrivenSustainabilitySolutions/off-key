import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { SystemLiveTelemetry } from "@/domain/system/systemLiveTelemetry";
import type { MonitoringTarget } from "@/domain/monitoring/serviceModel";
import PipelineEditor from "@/features/pipelines/PipelineEditor";
import PipelineWorkspace from "@/features/pipelines/PipelineWorkspace";
import { PipelineCreate } from "@/features/pipelines/PipelineCreate";
import type { ActiveService } from "@/types/monitoring";
import {
  normalizeCatalog,
  normalizeDefinition,
  normalizeLayout,
  normalizeView,
} from "@/features/pipelines/contracts";
import { pipelinesApi } from "@/features/pipelines/api";
import { dojoApi } from "@/features/dojo/api";
import { useDesignTest } from "@/features/dojo/designTest";
import { DesignTestContext } from "@/features/pipelines/designTest";
import { clearNavigationDrafts } from "@/lib/navigation-draft";
import { ApiRequestError } from "@/lib/api-client";
import { asServedList, runOf } from "./support/fixtures/pipelines";

const access = vi.hoisted(() => ({ dojo: false }));
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ userId: 1,
  can: (permission: string) => access.dojo && permission === "use_dojo" }) }));
vi.mock("@/features/dojo/api", () => ({ dojoApi: { datasets: vi.fn(), importHistory: vi.fn(), createRun: vi.fn(), run: vi.fn() } }));
vi.mock("@/components/theme-provider", () => ({
  useTheme: () => ({ resolvedTheme: "light" }),
}));
vi.mock("@/features/pipelines/api", () => ({
  pipelinesApi: {
    get: vi.fn(),
    save: vi.fn(),
    metadata: vi.fn(),
    validate: vi.fn(),
    create: vi.fn(),
    revision: vi.fn(),
    apply: vi.fn(), activation: vi.fn(), cancel: vi.fn(), list: vi.fn(), catalog: vi.fn(), service: vi.fn(),
    blocks: vi.fn(),
  },
}));

const definition = normalizeDefinition({
  input_slots: [{ id: "value", label: "Value" }],
  nodes: [
    { id: "input", kind: "source", component: "source.aligned" },
    { id: "detector", kind: "detector", component: "detector:test" },
    { id: "calibrate", kind: "calibration", component: "calibrate.fixed_split" },
    { id: "policy", kind: "policy", component: "policy.quantile" },
    { id: "output", kind: "output", component: "output.evidence" },
  ],
  edges: [
    { source: "input", target: "detector" },
    { source: "detector", target: "calibrate" },
    { source: "calibrate", target: "policy" },
    { source: "policy", target: "output" },
  ],
});
const catalog = normalizeCatalog({
  catalog_id: "catalog",
  authoring_enabled: true,
  templates: [],
  components: asServedList([
    {
      id: "source.aligned",
      kind: "source",
      group: "input",
      label: "Inputs",
      description: "Aligned values",
      input_type: null,
      output_type: "features",
    },
    {
      id: "detector:test",
      kind: "detector",
      group: "detector",
      label: "Detector",
      description: "Scores",
      learning: "online",
      input_type: "features",
      output_type: "scores",
    },
    {
      id: "calibrate.fixed_split",
      kind: "calibration",
      group: "calibration",
      label: "Fixed split",
      description: "Calibration",
      family: "conformal",
      coverage: "exchangeable",
      input_type: "scores",
      output_type: "p_values",
    },
    {
      id: "policy.quantile",
      kind: "policy",
      group: "policy",
      label: "Threshold",
      description: "Threshold",
      input_type: "p_values",
      output_type: "decisions",
    },
    {
      id: "output.evidence",
      kind: "output",
      group: "output",
      label: "Evidence",
      description: "Evidence",
      input_type: "decisions",
      output_type: "evidence",
    },
  ]),
});
const pipeline = () =>
  normalizeView({
    id: "design",
    name: "Room pipeline",
    description: "",
    archived: false,
    version: 1,
    draft: definition,
    layout: normalizeLayout(),
    revisions: [
      {
        id: "revision",
        pipeline_id: "design",
        number: 1,
        fingerprint: "hash",
        catalog_id: "catalog",
        created_at: "2026-10-16T12:00:00Z",
      },
    ],
    created_at: "2026-10-16T12:00:00Z",
    updated_at: "2026-10-16T12:00:00Z",
  });
const props = () => ({
  id: "design",
  initialBindings: undefined as Record<string, string> | undefined,
  catalog,
  canEdit: true,
  targets: [target],
  initialTarget: "room" as string | undefined,
  services: [],
  byStream: new Map<string, Set<string>>(),
  collectionReady: true,
  onBack: vi.fn(),
  onManage: vi.fn(),
  onRevision: vi.fn(),
  onStarted: vi.fn(),
});


const target: MonitoringTarget = { id: "room", label: "Room", inputs: [
  { path: "Room", place: "Room", stream: { id: "current", label: "Current", unit: "A", category: "Electrical", value_type: "number", topic: "fixture/current", broker_id: "broker" },
    binding: { policy: { mode: "original", interval_seconds: 10 } } },
] };
const telemetry = new SystemLiveTelemetry();
vi.mock("@/features/workspace/catalogue-context", () => ({ useCatalogue: () => ({ system: { snapshot: null }, document: undefined, telemetry, liveStreamIds: [], previewStreamIds: [] }) }));
beforeEach(() => {
  vi.resetAllMocks(); clearNavigationDrafts(); access.dojo = false;
  vi.mocked(dojoApi.datasets).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(pipelinesApi.get).mockResolvedValue(pipeline());
  vi.mocked(pipelinesApi.validate).mockImplementation(async (definition) => ({ valid: true, definition: normalizeDefinition(definition), issues: [], features: {}, provenance_complete: true }));
  vi.mocked(pipelinesApi.list).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(pipelinesApi.blocks).mockResolvedValue([]);
  vi.mocked(pipelinesApi.revision).mockImplementation(async (_id, id) => {
    if (id !== "revision") throw new ApiRequestError("Published revision not found", 404);
    return { ...pipeline().revisions[0]!, definition };
  });
  vi.mocked(pipelinesApi.apply).mockResolvedValue({ id: "activation", phase: "requested", monitor_id: "service", run_id: "run", predecessor_monitor_id: null, error: null, created_at: "2026-10-20T10:00:00Z", updated_at: "2026-10-20T10:00:00Z" });
  vi.mocked(pipelinesApi.activation).mockResolvedValue({ id: "activation", phase: "requested", monitor_id: "service", run_id: "run", predecessor_monitor_id: null, error: null, created_at: "2026-10-20T10:00:00Z", updated_at: "2026-10-20T10:00:00Z" });
  vi.mocked(pipelinesApi.save).mockImplementation(async (_id, body) => ({ ...pipeline(), name: body.name!, description: body.description!, version: 2, draft: normalizeDefinition(body.definition), layout: normalizeLayout(body.layout) }));
});
/** A step's settings, which the kind of the step heads. */
const stepSettings = () => screen.getByRole("complementary", { name: "Step settings" });

function mount(overrides: Partial<ReturnType<typeof props>> = {}) {
  const callbacks = { ...props(), ...overrides };
  const result = render(<MemoryRouter><PipelineEditor {...callbacks} /></MemoryRouter>);
  return { ...result, callbacks };
}
async function settings() { fireEvent.click(await screen.findByRole("button", { name: "Monitor settings" })); }
async function inputStep() { fireEvent.click(await screen.findByRole("button", { name: /^Input: / })); }
async function saveDialog() { fireEvent.click(await screen.findByRole("button", { name: "Save template" })); return screen.findByRole("dialog"); }

describe("simple monitoring setup", () => {
  const phases: MonitoringTarget = { ...target, inputs: ["AC1", "AC2", "AC3"].map((label) => ({
    ...target.inputs[0]!, stream: { ...target.inputs[0]!.stream, id: label, label },
  })) };
  const standardCatalog = { ...catalog, templates: [{ id: "adaptive_stream", name: "Adaptive stream", definition, layout: normalizeLayout() }] };

  it("applies AC1 and AC3 directly, retaining the subset through navigation and undo", async () => {
    const ui = <MemoryRouter><PipelineCreate {...props()} catalog={standardCatalog} targets={[phases]} /></MemoryRouter>;
    const view = render(ui);
    fireEvent.change(screen.getByRole("textbox", { name: "Monitor name" }), { target: { value: "Two phases" } });
    expect(document.title).toBe("Two phases – New monitor – Monitoring – Aberration");
    fireEvent.click(screen.getByRole("checkbox", { name: "Monitor AC2" }));
    expect((screen.getByRole("checkbox", { name: "Monitor AC1" }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("checkbox", { name: "Monitor AC2" }) as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Undo graph change" }));
    expect((screen.getByRole("checkbox", { name: "Monitor AC2" }) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Redo graph change" }));
    view.unmount(); render(ui);
    expect((screen.getByRole("checkbox", { name: "Monitor AC2" }) as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Start monitoring" }));
    await waitFor(() => expect(pipelinesApi.apply).toHaveBeenCalledOnce());
    const request = vi.mocked(pipelinesApi.apply).mock.calls[0]![0];
    expect(request.definition.input_slots).toEqual([{ id: "ac1", label: "AC1", unit: "A" }, { id: "ac3", label: "AC3", unit: "A" }]);
    expect(request.bindings).toEqual({ ac1: "AC1", ac3: "AC3" });
    expect(pipelinesApi.save).not.toHaveBeenCalled();
  });

  it("opens a new service at its readings and reaches each panel from the header", async () => {
    render(<MemoryRouter><PipelineCreate {...props()} catalog={standardCatalog} targets={[phases]} /></MemoryRouter>);
    expect(screen.getByRole("heading", { name: "Create monitor" })).toBeTruthy();
    expect(within(stepSettings()).getByText("Input")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Validate" })).toBeNull();
    // A new service leaves the detector to choose; the place kept for it offers the starter's own first.
    fireEvent.click(await screen.findByRole("button", { name: "Choose a detector" }));
    fireEvent.click(within(screen.getByRole("menu", { name: "Choose a detector" })).getByRole("menuitem", { name: /Suggested$/ }));
    expect(screen.queryByRole("button", { name: "Choose a detector" })).toBeNull();
    expect(within(stepSettings()).getByRole("combobox", { name: "Detector model" })).toBeTruthy();
    // A design has no strategy to switch; the service's settings say how its detectors learn.
    fireEvent.click(screen.getByRole("button", { name: "Monitor settings" }));
    expect(screen.getByRole("heading", { name: "Monitor settings" })).toBeTruthy();
    expect(screen.getByText(/The detectors take in every observation and keep adapting/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Static baseline" })).toBeNull();
    expect(screen.getByRole("spinbutton", { name: "Detector learning updates before calibration" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Before the first anomaly" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Input: Room, 3 readings" }));
    expect((screen.getByRole("checkbox", { name: "Monitor AC1" }) as HTMLInputElement).checked).toBe(true);
  });

  it("tests the design on the history of its readings, for members who may use the Dojo", async () => {
    // The composer checks a design 800 ms after its last change.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    onTestFinished(() => { vi.useRealTimers(); });
    vi.mocked(pipelinesApi.validate).mockImplementation(async (definition) => ({ definition: normalizeDefinition(definition),
      valid: !!definition.nodes?.some((node) => node.kind === "detector"), issues: [], features: {}, provenance_complete: true }));
    // The screen that mounts the composer hands it the test, where the member may use the Dojo.
    function Screen() {
      return <MemoryRouter><DesignTestContext.Provider value={useDesignTest()}>
        <PipelineCreate {...props()} catalog={standardCatalog} targets={[phases]} /></DesignTestContext.Provider></MemoryRouter>;
    }
    const ui = <Screen />;
    const view = render(ui);
    expect(screen.queryByRole("button", { name: "Test on history" })).toBeNull();
    expect(screen.queryByText("Values in the last test")).toBeNull();
    view.unmount();
    access.dojo = true;
    render(ui);
    const open = screen.getByRole("button", { name: "Test on history" });
    fireEvent.click(open);
    expect(screen.getByRole("heading", { name: "Test on history" })).toBeTruthy();
    // The detector is still to choose, so there is nothing to run yet.
    expect((screen.getByRole("button", { name: "Run test" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Checking the design…")).toBeTruthy();
    await vi.advanceTimersByTimeAsync(800);
    expect(await screen.findByText(/The design is not ready to run/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Run test" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Close test" }));
    expect(screen.queryByRole("heading", { name: "Test on history" })).toBeNull();
    expect(document.activeElement).toBe(open);
    fireEvent.click(screen.getByRole("button", { name: "Choose a detector" }));
    fireEvent.click(within(screen.getByRole("menu", { name: "Choose a detector" })).getByRole("menuitem", { name: /Suggested$/ }));
    fireEvent.change(screen.getByRole("textbox", { name: "Monitor name" }), { target: { value: "Three phases" } });
    fireEvent.click(open);
    await vi.advanceTimersByTimeAsync(800);
    await waitFor(() => expect((screen.getByRole("button", { name: "Run test" }) as HTMLButtonElement).disabled).toBe(false));
    // The run stays queued: the button that opens the panel says so while the panel is closed.
    vi.mocked(dojoApi.importHistory).mockResolvedValue({ id: "copy", name: "Room · last 7 days", description: "", origin: "history",
      point_count: 3, series_count: 3, start_at: null, end_at: null, created_by: 1, labels_hidden: false, created_at: "2026-10-20T10:00:00Z", source: {},
      series: ["AC1", "AC2", "AC3"].map((id, position) => ({ id: `s-${id}`, position, name: id, unit: "A", reading_id: id,
        point_count: 1, start_at: null, end_at: null })) });
    const queued = { id: "run", dataset_id: "copy", name: "", status: "queued" as const, strategy: "adaptive_stream", points_total: 3,
      points_read: 0, result_count: 0, alarm_count: 0, error: null, created_by: 1, created_at: "2026-10-20T10:00:00Z",
      started_at: null, finished_at: null, definition: {}, bindings: [], alignment: {}, cancel_requested: false, stats: {} };
    vi.mocked(dojoApi.createRun).mockResolvedValue(queued);
    vi.mocked(dojoApi.run).mockResolvedValue(queued);
    fireEvent.click(screen.getByRole("button", { name: "Run test" }));
    await waitFor(() => expect(dojoApi.createRun).toHaveBeenCalled());
    expect(vi.mocked(dojoApi.importHistory).mock.calls[0]![0]).toMatchObject({ name: "Room · last 7 days", reading_ids: ["AC1", "AC2", "AC3"] });
    const started = vi.mocked(dojoApi.createRun).mock.calls[0]![0];
    expect(started.name).toMatch(/^Three phases · /);
    expect(new Set(Object.values(started.bindings))).toEqual(new Set(["s-AC1", "s-AC2", "s-AC3"]));
    expect(started.definition.nodes?.some((node) => node.kind === "detector")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Close test" }));
    expect(await screen.findByRole("button", { name: "Test on history, waiting…" })).toBeTruthy();
    // A step's settings hold the values it had in the last test under what leaves it, folded until asked for.
    fireEvent.click(screen.getByRole("button", { name: "Step settings" }));
    const values = within(screen.getByRole("region", { name: "Leaves" })).getByText("Values in the last test").closest("details")!;
    expect(values.open).toBe(false);
    values.open = true;
    fireEvent(values, new Event("toggle"));
    expect(await within(values).findByText(/^The test is running\. The values that go into this step/)).toBeTruthy();
  });

  it("blocks an empty selection and excludes collection-off readings from Select all available", () => {
    const unavailable = { ...phases, inputs: phases.inputs.map((input, index) => index === 1
      ? { ...input, binding: { ...input.binding, policy: { ...input.binding.policy, mode: "off" as const } } } : input) };
    render(<MemoryRouter><PipelineCreate {...props()} catalog={standardCatalog} targets={[unavailable]} /></MemoryRouter>);
    fireEvent.change(screen.getByRole("textbox", { name: "Monitor name" }), { target: { value: "Two phases" } });
    expect((screen.getByRole("checkbox", { name: "Monitor AC2" }) as HTMLInputElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    fireEvent.click(screen.getByRole("button", { name: "Start monitoring" }));
    expect(screen.getByText("Select at least one available reading to monitor.")).toBeTruthy();
    expect(pipelinesApi.apply).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Select all available" }));
    expect(screen.getByText("2 readings selected")).toBeTruthy();
  });

  it("lists only sources that are receiving data under Readings from", async () => {
    render(<MemoryRouter><PipelineCreate {...props()} catalog={standardCatalog} targets={[phases]} /></MemoryRouter>);
    fireEvent.click(screen.getByRole("button", { name: "Choose monitoring inputs" }));
    expect(await screen.findByText("No inputs receiving data.")).toBeTruthy();
  });

  it("explains unrecorded readings and preselects the opening reading once it is recorded", () => {
    const unrecorded = { ...phases, inputs: phases.inputs.map((input) => ({ ...input, binding: { ...input.binding, policy: { ...input.binding.policy, mode: "off" as const } } })) };
    const view = render(<MemoryRouter><PipelineCreate {...props()} catalog={standardCatalog} targets={[unrecorded]} initialReading="AC2" /></MemoryRouter>);
    expect(screen.getByText(/Recording is off for/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Turn on recording in Sources" }).getAttribute("href")).toContain("reading=AC2");
    expect(phases.inputs.every((input) => (screen.getByRole("checkbox", { name: `Monitor ${input.stream.label}` }) as HTMLInputElement).disabled)).toBe(true);
    view.rerender(<MemoryRouter><PipelineCreate {...props()} catalog={standardCatalog} targets={[phases]} initialReading="AC2" /></MemoryRouter>);
    expect(screen.queryByText(/recorded yet/)).toBeNull();
    expect((screen.getByRole("checkbox", { name: "Monitor AC2" }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByRole("checkbox", { name: "Monitor AC1" }) as HTMLInputElement).checked).toBe(false);
  });

  it("removes and restores a named template input directly on the setup page", async () => {
    const inputSlots = phases.inputs.map((input, index) => ({ id: `phase_${index + 1}`, label: input.stream.label, unit: "A" }));
    render(<MemoryRouter><PipelineCreate {...props()} targets={[phases]}
      initialDesign={{ ...pipeline(), draft: { ...definition, input_slots: inputSlots } }} /></MemoryRouter>);
    // A saved design opens at its graph; the header leads to its readings.
    expect(screen.queryByRole("heading", { name: "Input" })).toBeNull();
    await inputStep();
    fireEvent.click(screen.getByRole("button", { name: "Remove reading for AC2" }));
    expect(screen.queryByRole("combobox", { name: "Reading for AC2" })).toBeNull();
    fireEvent.change(screen.getByRole("combobox", { name: "Add reading" }), { target: { value: "AC2" } });
    expect((screen.getByRole("combobox", { name: "Reading for AC2" }) as HTMLSelectElement).value).toBe("AC2");
    fireEvent.click(screen.getByRole("button", { name: "Undo graph change" }));
    fireEvent.click(screen.getByRole("button", { name: "Start monitoring" }));
    await waitFor(() => expect(pipelinesApi.apply).toHaveBeenCalledOnce());
    const request = vi.mocked(pipelinesApi.apply).mock.calls[0]![0];
    expect(request.definition.input_slots).toEqual([inputSlots[0], inputSlots[2]]);
    expect(request.bindings).toEqual({ phase_1: "AC1", phase_3: "AC3" });
  });

  it("tracks a replacement after its predecessor disappears from the active service list", async () => {
    const old: ActiveService = { id: "old", display_name: "Existing health", reading_ids: [], active: true,
      operational_status: { stage: "operational", is_stale: false, message_count: 10, processed_message_count: 10 } };
    const callbacks = props();
    const context = { id: "old", replace: true };
    const ui = (replaceService?: ActiveService) => <MemoryRouter><PipelineCreate {...callbacks} initialDesign={pipeline()}
      sourceService={context} replaceService={replaceService} activationBlocked={replaceService ? undefined : "Previous service retired"} /></MemoryRouter>;
    const view = render(ui(old));
    fireEvent.click(await screen.findByRole("button", { name: "Update monitoring" }));
    await waitFor(() => expect(pipelinesApi.apply).toHaveBeenCalledOnce());
    expect(vi.mocked(pipelinesApi.apply).mock.calls[0]![0].replace_monitor_id).toBe("old");
    view.rerender(ui());
    expect((screen.getByRole("textbox", { name: "Monitor name" }) as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByRole("heading", { name: "Preparing your monitor" })).toBeTruthy();
    expect(screen.queryByText("Previous service retired")).toBeNull();
    vi.mocked(pipelinesApi.activation).mockResolvedValue({ id: "activation", phase: "succeeded", monitor_id: "service", run_id: "run",
      predecessor_monitor_id: "old", error: null, created_at: "2026-10-20T10:00:00Z", updated_at: "2026-10-20T10:00:00Z" });
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await waitFor(() => expect(callbacks.onStarted).toHaveBeenCalledWith("service"));
  });
  it("starts a service in shadow, and an update without it takes the service live", async () => {
    const view = render(<MemoryRouter><PipelineCreate {...props()} initialDesign={pipeline()} /></MemoryRouter>);
    await settings();
    const shadow = () => screen.getByRole("checkbox", { name: /^Shadow run/ }) as HTMLInputElement;
    expect(shadow().checked).toBe(false);
    fireEvent.click(shadow());
    fireEvent.click(screen.getByRole("button", { name: "Start in shadow" }));
    await waitFor(() => expect(pipelinesApi.apply).toHaveBeenCalledOnce());
    expect(vi.mocked(pipelinesApi.apply).mock.calls[0]![0]).toMatchObject({ shadow: true, replace_monitor_id: null });
    view.unmount();
    clearNavigationDrafts();
    // An update of a shadow service stays in shadow until the member takes it live.
    const old: ActiveService = { id: "old", display_name: "Existing health", reading_ids: [], active: true, shadow: true,
      operational_status: { stage: "operational", is_stale: false, message_count: 10, processed_message_count: 10 } };
    render(<MemoryRouter><PipelineCreate {...props()} initialDesign={pipeline()} replaceService={old}
      predecessor={{ run: runOf(definition), history: [], definition, layout: normalizeLayout() }} /></MemoryRouter>);
    await settings();
    expect(shadow().checked).toBe(true);
    expect(screen.getByRole("button", { name: "Update in shadow" })).toBeTruthy();
    expect(screen.queryByText(/Compared with what runs now/)).toBeNull();
    fireEvent.click(shadow());
    expect(screen.getByText("Compared with what runs now: Goes live.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Update monitoring" }));
    await waitFor(() => expect(pipelinesApi.apply).toHaveBeenCalledTimes(2));
    expect(vi.mocked(pipelinesApi.apply).mock.calls[1]![0]).toMatchObject({ shadow: false, replace_monitor_id: "old" });
  });
  it("takes a shadow service live from its own update, already out of shadow", async () => {
    const old: ActiveService = { id: "old", display_name: "Existing health", reading_ids: [], active: true, shadow: true,
      operational_status: { stage: "operational", is_stale: false, message_count: 10, processed_message_count: 10 } };
    render(<MemoryRouter><PipelineCreate {...props()} initialDesign={pipeline()} replaceService={old} goLive
      predecessor={{ run: runOf(definition), history: [], definition, layout: normalizeLayout() }} /></MemoryRouter>);
    await settings();
    expect((screen.getByRole("checkbox", { name: /^Shadow run/ }) as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText("Compared with what runs now: Goes live.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Update monitoring" }));
    await waitFor(() => expect(pipelinesApi.apply).toHaveBeenCalledOnce());
    expect(vi.mocked(pipelinesApi.apply).mock.calls[0]![0]).toMatchObject({ shadow: false, replace_monitor_id: "old" });
  });
  it("keeps a failed service load visible when the catalog arrives afterwards", async () => {
    let finishCatalog!: (value: typeof catalog) => void;
    vi.mocked(pipelinesApi.catalog).mockImplementation(() => new Promise((resolve) => { finishCatalog = resolve; }));
    vi.mocked(pipelinesApi.service).mockRejectedValue(new Error("Previous service unavailable"));
    render(<MemoryRouter initialEntries={["/?create=monitoring&replace=missing"]}>
      <PipelineWorkspace services={[]} index={{ targets: [], inputs: new Map(), byStream: new Map() }}
        canEdit onBack={() => {}} onStarted={() => {}} />
    </MemoryRouter>);
    await waitFor(() => expect(pipelinesApi.service).toHaveBeenCalled());
    await act(async () => { finishCatalog(catalog); });
    expect((await screen.findByRole("alert")).textContent).toContain("Previous service unavailable");
    expect(screen.queryByText("Loading monitor configuration…")).toBeNull();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });
  it("shows service details and applies the edited graph without saving or publishing a template", async () => {
    mount();
    const name = await screen.findByRole("textbox", { name: "Monitor name" });
    fireEvent.change(name, { target: { value: "Room health" } });
    await inputStep();
    expect((screen.getByRole("combobox", { name: "Reading for Value" }) as HTMLSelectElement).value).toBe("current");
    expect(screen.queryByRole("button", { name: /Publish revision|Save draft|Start revision/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Start monitoring" }));
    await waitFor(() => expect(pipelinesApi.apply).toHaveBeenCalled());
    expect(vi.mocked(pipelinesApi.apply).mock.calls[0]![0]).toEqual(expect.objectContaining({ display_name: "Room health", definition, bindings: { value: "current" } }));
    expect(pipelinesApi.save).not.toHaveBeenCalled();
    expect((screen.getByRole("textbox", { name: "Monitor name" }) as HTMLInputElement).disabled).toBe(true);
  });
  it("starts on the readings a Dojo run suggested for each slot", async () => {
    const pump: MonitoringTarget = { id: "pump", label: "Pump", inputs: ["main", "spare"].map((id) => ({
      ...target.inputs[0]!, stream: { ...target.inputs[0]!.stream, id, label: id } })) };
    mount({ initialTarget: undefined, targets: [target, pump], initialBindings: { value: "spare" } });
    await inputStep();
    expect((screen.getByRole("combobox", { name: "Reading for Value" }) as HTMLSelectElement).value).toBe("spare");
  });
  it("focuses the missing name and retains the edited graph", async () => {
    mount();
    fireEvent.change(await screen.findByRole("textbox", { name: "Monitor name" }), { target: { value: "  " } });
    fireEvent.click(screen.getByRole("button", { name: "Start monitoring" }));
    expect(screen.getByText("Enter a monitor name.")).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Monitor name" }));
    expect(pipelinesApi.apply).not.toHaveBeenCalled();
  });
  it("opens the Input step when Apply finds a reading missing", async () => {
    mount({ targets: [{ ...target, inputs: [] }] });
    fireEvent.click(await screen.findByRole("button", { name: "Start monitoring" }));
    expect(within(stepSettings()).getByText("Input")).toBeTruthy();
    expect(screen.getByText(/Choose a different, collected reading for each input/)).toBeTruthy();
    expect(pipelinesApi.apply).not.toHaveBeenCalled();
  });
  it("blocks an invalid processing graph before reserving a start", async () => {
    vi.mocked(pipelinesApi.validate).mockImplementation(async (definition) => ({ valid: false, definition: normalizeDefinition(definition), issues: [{ code: "disconnected", message: "Connect the detector" }], features: {}, provenance_complete: true }));
    mount(); fireEvent.click(await screen.findByRole("button", { name: "Start monitoring" }));
    // What stops the start opens as a list beside the status, without a banner that moves the page.
    await screen.findByRole("heading", { name: "Needs attention" });
    expect(screen.getByText("Connect the detector")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(pipelinesApi.apply).not.toHaveBeenCalled();
  });
  it("opens runtime preflight errors beside the affected parameter before correction", async () => {
    const described = structuredClone(catalog);
    described.components.find(item => item.id === "detector:test")!.fields = [
      { name: "window", label: "Window", type: "integer", default: 8, has_default: true },
    ];
    vi.mocked(pipelinesApi.apply).mockResolvedValue({ id: "activation", phase: "failed",
      monitor_id: "service", run_id: "run", predecessor_monitor_id: null, error: "Constructor rejected parameters",
      issues: [{ code: "invalid_value", message: "Choose a positive window", node_id: "detector", parameter_path: ["window"] }],
      created_at: "2026-10-20T10:00:00Z", updated_at: "2026-10-20T10:00:00Z" });
    mount({ catalog: described });
    fireEvent.click(await screen.findByRole("button", { name: "Start monitoring" }));
    // The failure covers the setup; its issue leads back to the setup, at the parameter to correct.
    await screen.findByRole("heading", { name: "Monitoring could not start" });
    fireEvent.click(screen.getByRole("button", { name: "Choose a positive window" }));
    expect(screen.queryByRole("heading", { name: "Monitoring could not start" })).toBeNull();
    const control = screen.getByRole("spinbutton", { name: "Window" }) as HTMLInputElement;
    expect(control.getAttribute("aria-invalid")).toBe("true");
    expect(control.disabled).toBe(false);
    fireEvent.change(control, { target: { value: "9" } });
    expect(control.value).toBe("9");
  });
  it("waits for collection before applying", async () => {
    mount({ collectionReady: false }); fireEvent.click(await screen.findByRole("button", { name: "Start monitoring" }));
    expect(screen.getByText(/Waiting for recording settings to apply/)).toBeTruthy(); expect(pipelinesApi.apply).not.toHaveBeenCalled();
  });
  it("saves a template under an independent name without starting a service", async () => {
    mount(); await saveDialog();
    fireEvent.change(screen.getByRole("textbox", { name: "Template name" }), { target: { value: "Reusable health" } });
    fireEvent.click(screen.getByRole("button", { name: "Update template" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(pipelinesApi.save).toHaveBeenCalledWith("design", expect.objectContaining({ name: "Reusable health", expected_version: 1 }));
    expect((screen.getByRole("textbox", { name: "Monitor name" }) as HTMLInputElement).value).toBe("Room pipeline");
    expect(pipelinesApi.apply).not.toHaveBeenCalled();
  });
  it("downloads the design as a file and opens a file in its place", async () => {
    const blobs: Blob[] = [];
    // jsdom has no object URLs and follows no download link.
    Object.assign(URL, { createObjectURL: (blob: Blob) => { blobs.push(blob); return "blob:design"; }, revokeObjectURL: () => {} });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    mount(); const dialog = await saveDialog();
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Template name" }), { target: { value: "Room health" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Download as a file" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(click).toHaveBeenCalledTimes(1);
    const written = JSON.parse(await blobs[0]!.text());
    expect(written).toMatchObject({ format: "aberration-design", schema_version: 1, name: "Room health", definition });
    expect(pipelinesApi.save).not.toHaveBeenCalled();

    const open = async (contents: string) => {
      fireEvent.click(screen.getByRole("button", { name: "Load template" }));
      fireEvent.change(await screen.findByLabelText("Design file"), { target: { files: [new File([contents], "shorter.design.json")] } });
    };
    // A design without its last step, as another tool might have written it.
    const shorter = { ...written, definition: { ...written.definition,
      nodes: written.definition.nodes.filter((node: { id: string }) => node.id !== "output"),
      edges: written.definition.edges.filter((edge: { target: string }) => edge.target !== "output") } };
    expect((screen.getByRole("button", { name: "Undo graph change" }) as HTMLButtonElement).disabled).toBe(true);
    await open(JSON.stringify(shorter));
    // The design on the canvas is checked as every change is; Undo brings the previous one back.
    await waitFor(() => expect((screen.getByRole("button", { name: "Undo graph change" }) as HTMLButtonElement).disabled).toBe(false));
    await waitFor(() => expect(vi.mocked(pipelinesApi.validate).mock.lastCall![0].nodes!.map((node) => node.id))
      .toEqual(["input", "detector", "calibrate", "policy"]));
    expect(screen.queryByRole("alert")).toBeNull();

    await open("not a design");
    expect((await screen.findByRole("alert")).textContent).toBe("This file is not a design: it does not hold JSON.");

    // A file dropped on the canvas is opened the same way.
    fireEvent.drop(screen.getByLabelText("Pipeline graph"), { dataTransfer: { getData: () => "",
      files: [new File([JSON.stringify(written)], "room-health.design.json")] } });
    await waitFor(() => expect(vi.mocked(pipelinesApi.validate).mock.lastCall![0].nodes).toHaveLength(5));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    click.mockRestore();
  });
  it("preserves a concurrent template conflict and allows saving a separate copy", async () => {
    vi.mocked(pipelinesApi.save).mockRejectedValueOnce(new ApiRequestError("The template changed", 409));
    vi.mocked(pipelinesApi.create).mockResolvedValue({ ...pipeline(), id: "copy" });
    mount(); await saveDialog(); fireEvent.click(screen.getByRole("button", { name: "Update template" }));
    await screen.findByText("The template changed");
    expect((screen.getByRole("button", { name: "Update template" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Save as new template" }));
    await waitFor(() => expect(pipelinesApi.create).toHaveBeenCalledOnce());
    expect(pipelinesApi.apply).not.toHaveBeenCalled();
  });
  it("retains unsaved names and learning settings across navigation", async () => {
    const first = mount(); fireEvent.change(await screen.findByRole("textbox", { name: "Monitor name" }), { target: { value: "Unsaved service" } });
    await settings(); fireEvent.change(screen.getByRole("spinbutton", { name: "Calibration observations" }), { target: { value: "123" } });
    first.unmount(); mount();
    expect((await screen.findByRole("textbox", { name: "Monitor name" }) as HTMLInputElement).value).toBe("Unsaved service");
    await settings(); expect((screen.getByRole("spinbutton", { name: "Calibration observations" }) as HTMLInputElement).value).toBe("123");
  });
  it("opens a historical configuration independently of unsaved template edits", async () => {
    const current = mount();
    await screen.findByRole("textbox", { name: "Monitor name" });
    await settings();
    fireEvent.change(screen.getByRole("spinbutton", { name: "Calibration observations" }), { target: { value: "123" } });
    current.unmount();
    render(<MemoryRouter><PipelineEditor {...props()} revisionId="revision" /></MemoryRouter>);
    await screen.findByRole("textbox", { name: "Monitor name" });
    await settings();
    expect((screen.getByRole("spinbutton", { name: "Calibration observations" }) as HTMLInputElement).value).toBe("360");
  });
  it("fails closed when a historical revision cannot load", async () => {
    render(<MemoryRouter><PipelineEditor {...props()} revisionId="missing" /></MemoryRouter>);
    await screen.findByText(/Published revision not found/);
    expect(screen.queryByRole("button", { name: "Start monitoring" })).toBeNull();
  });
  it("does not offer authoring when the operator disabled it", async () => {
    mount({ catalog: { ...catalog, authoring_enabled: false } });
    await screen.findByText("Monitoring configuration is disabled for this deployment.");
    expect(screen.queryByRole("button", { name: "Start monitoring" })).toBeNull();
  });
});
