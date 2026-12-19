import { clearNavigationDrafts } from "@/lib/navigation-draft";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider, useLocation } from "react-router-dom";
import { ApplicationWorkspace } from "@/app/ApplicationWorkspace";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError, apiUtils } from "@/lib/api-client";
import { formatDay } from "@/lib/format-time";
import MonitoringWorkspace from "@/pages/MonitoringWorkspace";
import SystemCatalogue from "@/pages/SystemCatalogue";
import Reporting from "@/pages/Anomalies";
import { buildNavigationIndex } from "@/domain/system/navigationIndex";
import { loadExplorerPreferences } from "@/features/workspace/preferences";
import { createEmptySystem } from "@/domain/system/systemDocument";
import type { Alarm, AlarmPage, AlarmQuery } from "@/types/telemetry";
import type { ActiveService } from "@/types/monitoring";
import type { SystemDocument, SystemSnapshot } from "@/types/system";
import { alarm } from "./support/fixtures/monitoring";
import { mqttConnection } from "./support/fixtures/system";

const everything = ["manage_sources", "manage_monitors", "manage_alarms", "manage_members"];
const auth = vi.hoisted(() => {
  const auth = { userId: 1 as number | null, isAuthenticated: true, isGuest: false, permissions: [] as string[],
    can: (permission: string) => auth.permissions.includes(permission) };
  return auth;
});
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@/components/theme-provider", () => ({ useTheme: () => ({ resolvedTheme: "light", setTheme: vi.fn() }) }));
vi.mock("@/features/charts/EChart", () => ({ EChart: () => <div role="img" aria-label="Received values" /> }));
vi.mock("@/lib/api-client", async (original) => {
  const actual = await original<typeof import("@/lib/api-client")>();
  return { ...actual, apiUtils: { ...actual.apiUtils, get: vi.fn(), patch: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } };
});
// jsdom has no viewport measurements; preserve row rendering and component keyboard handlers.
vi.mock("@tanstack/react-virtual", () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getTotalSize: () => count * 72,
    getVirtualItems: () => Array.from({ length: count }, (_, index) => ({ index, key: index, start: index * 72, size: 72 })),
    measureElement: vi.fn(), scrollToOffset: vi.fn(), scrollToIndex: vi.fn(),
  }),
}));

const fixture = (): SystemDocument => ({
  ...createEmptySystem(), label: "North building",
  brokers: [mqttConnection({ id: "broker", label: "Building broker", host: "broker.example.test" })],
  devices: [{ id: "station", label: "Room station", kind: "sensor", broker_id: "broker" }],
  readings: ["temperature", "humidity"].map((id) => ({ id, label: id === "temperature" ? "Air temperature" : "Relative humidity", broker_id: "broker", device_id: "station", topic: `weather/${id}`, value_type: "number", category: "Environment" })),
  groups: [{ id: "roof", label: "Roof", member_ids: ["station", "temperature"] }],
});
const snapshot = (document = fixture(), revision = 7, canEdit = true): SystemSnapshot => ({
  document, revision, can_edit: canEdit, storage_origin: "saved",
  runtime: { mode: "configured_only", message: "Configuration only", collection_revision: 1, collection: { revision: 1, status: "applied" },
    bindings: Object.fromEntries(["temperature", "humidity"].map(id => [id, { broker_id: "broker", policy: { mode: "off", interval_seconds: 10 } }])) },
});
function Location() { return <output data-testid="location">{useLocation().search}</output>; }
function makeRouter(path = "/") {
  return createMemoryRouter([{ element: <ApplicationWorkspace />, children: [
    { path: "/", element: <><MonitoringWorkspace /><Location /></> },
    { path: "/sources", element: <><SystemCatalogue /><Location /></> },
    { path: "/anomalies", element: <><Reporting /><Location /></> },
  ] }], { initialEntries: [path] });
}
const mount = (path = "/") => {
  const router = makeRouter(path);
  return { ...render(<RouterProvider router={router} />), router };
};
/** The shared catalogue has loaded, whichever workspace is open. */
async function loaded() {
  await waitFor(() => expect(vi.mocked(apiUtils.get).mock.calls.some(([path]) => path === "/v1/catalogue")).toBe(true));
  await screen.findByRole("navigation", { name: "Workspace" });
  await act(async () => {});
}
/** The catalogue is the Sources overview: open it from the sidebar unless it is showing. */
async function openCatalogue() {
  if (!screen.queryByRole("navigation", { name: "Catalogue" })) {
    fireEvent.click(within(screen.getByRole("navigation", { name: "Workspace" })).getByRole("link", { name: "Sources" }));
  }
  await screen.findByRole("button", { name: "Building broker, open" });
}
/** Opens a branch of the catalogue unless it is open already. */
async function expand(label: string) {
  const closed = screen.queryByRole("button", { name: `Expand ${label}` });
  if (closed) fireEvent.click(closed);
  await screen.findByRole("button", { name: `Collapse ${label}` });
}
async function enterReadings() {
  await openCatalogue();
  for (const branch of ["Building broker", "Room station", "weather"]) await expand(branch);
}
/** From a source page, back to the catalogue. */
function backToSources() {
  fireEvent.click(screen.getByRole("button", { name: "Sources" }));
}
async function selectTemperature() {
  await enterReadings();
  fireEvent.click(screen.getByRole("button", { name: "Air temperature, preview" }));
  return screen.findByRole("region", { name: "Reading preview" });
}
/** Catalogue settings open from the application menu. */
async function openCatalogueSettings() {
  fireEvent.keyDown(screen.getByRole("button", { name: "Account menu" }), { key: "Enter" });
  fireEvent.click(await screen.findByRole("menuitem", { name: "Settings" }));
  const dialog = await screen.findByRole("dialog", { name: "Settings" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Catalogue" }));
}
function fileFor(document: SystemDocument) {
  const file = new File([], "system.json", { type: "application/json" });
  Object.defineProperty(file, "text", { value: async () => JSON.stringify(document) });
  return file;
}

beforeAll(async () => {
  await import("@/features/readings/ExplorerPreview");
  await import("@/features/pipelines/PipelineWorkspace");
});

import pipelineCatalogFixture from "./support/fixtures/pipelineCatalog.generated.json";

const defaultCatalog = pipelineCatalogFixture;
/** What an endpoint a test does not set answers: no recorded history, or nothing. */
const otherwise = (endpoint: string) => endpoint.includes("/measurements/buckets?")
  ? { representation: "raw", points: [], interval_ms: 0, sample_count: 0, extent: null }
  : endpoint === "/v1/pipeline-components" ? defaultCatalog
  : [];
const emptyReport: AlarmPage = { items: [], next: null, summary: { count: 0, devices: 0, latest: null }, readings: [], unknown_reading_ids: [] };

beforeEach(() => {
  auth.userId = 1; auth.isAuthenticated = true; auth.isGuest = false; auth.permissions = everything;
  clearNavigationDrafts();
  vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? snapshot() : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: true } : otherwise(endpoint));
  vi.mocked(apiUtils.put).mockImplementation(async (_endpoint, payload) => snapshot((payload as { document: SystemDocument }).document, 8));
  vi.mocked(apiUtils.post).mockImplementation(async endpoint => endpoint === "/v1/alarms/query" ? emptyReport : endpoint === "/v1/pipelines/validate" ? { valid: true, issues: [], features: {} } : {});
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => window.setTimeout(callback, 0));
  vi.stubGlobal("cancelAnimationFrame", (handle: number) => window.clearTimeout(handle));
});

const service = (id = "service-one", name = "Room climate"): ActiveService => ({ id, display_name: name,
  reading_ids: ["temperature"], active: true, monitoring_strategy: "adaptive_stream", model_type: "aberrant_knn",
  operational_status: { stage: "operational", is_stale: false, message_count: 120, processed_message_count: 118, updated_at: "2026-10-11T10:00:00Z" } });
/** The account's favourites on a fake server; call after `withServices`. */
function favouritesServer() {
  const items: Array<{ kind: string; id: string }> = [];
  const get = vi.mocked(apiUtils.get).getMockImplementation()!;
  const post = vi.mocked(apiUtils.post).getMockImplementation()!;
  vi.mocked(apiUtils.get).mockImplementation(async (endpoint, options) => endpoint === "/v1/favorites" ? [...items] : get(endpoint, options));
  vi.mocked(apiUtils.post).mockImplementation(async (endpoint, body, options) => {
    if (endpoint === "/v1/favorites") { items.push(body as { kind: string; id: string }); return body; }
    return post(endpoint, body, options);
  });
  vi.mocked(apiUtils.delete).mockImplementation(async endpoint => {
    const params = new URLSearchParams(endpoint.split("?")[1]);
    items.splice(items.findIndex(item => item.kind === params.get("kind") && item.id === params.get("id")), 1);
    return undefined;
  });
  return items;
}
function withServices(services: ActiveService[]) {
  vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? snapshot()
    : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [...services], authoring_enabled: false } : /^\/v1\/monitors\/service-[a-z]+$/.test(endpoint) ? { configuration: { monitoring: {}, performance_config: {} } } : otherwise(endpoint));
}

describe("service-centred monitoring workspace", () => {
  it("says how many proposals wait and opens them, and says nothing when none does", async () => {
    const view = mount();
    await loaded();
    expect(screen.queryByRole("button", { name: /^Proposals/ })).toBeNull();
    view.unmount();
    const proposal = { id: "p1", name: "Pump vibration", reason: "The bearing ran hot.", author: "Night shift agent", author_kind: "agent",
      status: "open", test_run_id: null, replace_monitor_id: null, decided_by: null, decided_at: null, decision_note: null,
      created_at: "2026-11-12T08:00:00Z" };
    const get = vi.mocked(apiUtils.get).getMockImplementation()!;
    vi.mocked(apiUtils.get).mockImplementation(async (endpoint, options) => endpoint === "/v1/pipeline-proposals"
      ? { items: [proposal] } : endpoint === "/v1/pipeline-components" ? { catalog_id: "c", authoring_enabled: true, templates: [], components: [] }
        : get(endpoint, options));
    const { router } = mount();
    const waiting = await screen.findByRole("button", { name: "Proposals 1" });
    expect(vi.mocked(apiUtils.get).mock.calls.find(([endpoint]) => endpoint === "/v1/pipeline-proposals")?.[1])
      .toMatchObject({ params: { status: "open" } });
    fireEvent.click(waiting);
    expect(router.state.location.search).toBe("?view=proposals");
    expect(await screen.findByRole("heading", { name: "Proposals" })).toBeTruthy();
    expect(await screen.findByRole("article", { name: "Pump vibration" })).toBeTruthy();
    expect(document.title).toContain("Proposals");
  });

  it("waits for the catalogue before initializing a visual creation draft", async () => {
    let acceptSystem!: (value: SystemSnapshot) => void;
    let acceptWorkspace!: (value: { monitors: ActiveService[]; authoring_enabled: boolean }) => void;
    const systemPending = new Promise<SystemSnapshot>((resolve) => { acceptSystem = resolve; });
    const workspacePending = new Promise<{ monitors: ActiveService[]; authoring_enabled: boolean }>((resolve) => { acceptWorkspace = resolve; });
    const catalogPending = new Promise<never>(() => {});
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? systemPending
      : endpoint.startsWith("/v1/monitors/overview") ? workspacePending
      : endpoint === "/v1/pipeline-components" ? catalogPending : otherwise(endpoint));
    mount("/?create=monitoring&target=room-input");
    await screen.findByText("Opening monitoring setup…", { exact: true });
    await act(async () => { acceptWorkspace({ monitors: [], authoring_enabled: true }); });
    expect(screen.getByText("Opening monitoring setup…", { exact: true })).toBeTruthy();
    expect(apiUtils.get).not.toHaveBeenCalledWith("/v1/pipeline-components", expect.anything());
    await act(async () => { acceptSystem(snapshot()); });
    await waitFor(() => expect(apiUtils.get).toHaveBeenCalledWith("/v1/pipeline-components", expect.anything()));
  });

  it("offers only receiving entities in the input picker, including the exact broker and entity labels", async () => {
    const current = snapshot();
    current.document.devices.push({ id: "quiet", label: "Quiet charger", kind: "charger", broker_id: "broker" });
    current.document.readings.push({ id: "quiet-reading", label: "Quiet voltage", broker_id: "broker", device_id: "quiet", topic: "quiet/voltage", value_type: "number", category: "Test" });
    current.runtime.mode = "collection";
    current.runtime.bindings!.temperature!.policy = { mode: "sample", interval_seconds: 3600 };
    current.runtime.bindings!["quiet-reading"] = { broker_id: "broker", policy: { mode: "original", interval_seconds: 10 } };
    current.runtime.ingress = { revision: 1, status: "applied", sources: { broker: { state: "connected" } },
      readings: { temperature: { fresh_received_at: new Date().toISOString() } } };
    current.runtime.latest_readings = { "quiet-reading": { value: 230, received_at: new Date().toISOString(), is_snapshot: true } };
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? current
      : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: true } : otherwise(endpoint));
    mount();
    // The role shows Create at once; it is enabled once the catalogue and monitors have loaded.
    const create = await screen.findByRole("button", { name: /^Create$/ });
    await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(create);
    const picker = await screen.findByRole("button", { name: "Choose monitoring inputs" });
    fireEvent.click(picker);
    const choices = within(await screen.findByRole("dialog", { name: "Choose monitoring inputs" }));
    expect(choices.getByRole("button", { name: /Building broker \/ Room station/ })).toBeTruthy();
    expect(choices.queryByRole("button", { name: /Quiet charger/ })).toBeNull();
    const search = choices.getByRole("searchbox", { name: "Search sources" });
    fireEvent.change(search, { target: { value: "Quiet charger" } });
    expect(await choices.findByText("No matching inputs receiving data.")).toBeTruthy();
    fireEvent.change(search, { target: { value: "Air temperature" } });
    await choices.findByRole("button", { name: /Building broker \/ Room station/ });
    fireEvent.keyDown(search, { key: "ArrowDown" });
    fireEvent.keyDown(search, { key: "Enter" });
    expect(picker.textContent).toContain("Building broker / Room station");
    expect(screen.queryByRole("dialog", { name: "Choose monitoring inputs" })).toBeNull();
    expect(apiUtils.put).not.toHaveBeenCalled();
    expect(vi.mocked(apiUtils.post).mock.calls.filter(([endpoint]) => endpoint !== "/v1/pipelines/validate")).toEqual([]);
  });

  it("refreshes and expires input choices while open without clearing the selected entity", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
    const current = snapshot();
    current.runtime.mode = "collection";
    current.runtime.bindings!.temperature!.policy = { mode: "sample", interval_seconds: 3600 };
    current.runtime.ingress = { revision: 1, status: "applied", sources: { broker: { state: "connected" } }, readings: {} };
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? current
      : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: true } : otherwise(endpoint));
    mount("/?create=monitoring&reading=temperature");
    const picker = await screen.findByRole("button", { name: "Choose monitoring inputs" });
    fireEvent.click(picker);
    const choices = within(await screen.findByRole("dialog", { name: "Choose monitoring inputs" }));
    expect(choices.getByText("No inputs receiving data.")).toBeTruthy();
    const receivedAt = new Date().toISOString();
    vi.mocked(apiUtils.post).mockImplementation(async endpoint => endpoint === "/v1/pipelines/validate"
      ? { valid: true, issues: [], features: {} }
      : { revision: current.revision, runtime: { ...current.runtime,
        ingress: { ...current.runtime.ingress, readings: { temperature: { fresh_received_at: receivedAt } } } } });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(choices.getByRole("button", { name: /Building broker \/ Room station/ })).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(115_000); });
    expect(choices.getByText("No inputs receiving data.")).toBeTruthy();
    expect(picker.textContent).toContain("Building broker / Room station");
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("filters online topics without changing selection or search and restores hidden readings when disabled", async () => {
    const current = snapshot();
    current.runtime.mode = "collection";
    current.runtime.bindings!.temperature!.policy = { mode: "sample", interval_seconds: 3600 };
    current.runtime.ingress = { revision: 1, status: "applied", sources: { broker: { state: "connected" } },
      readings: { temperature: { fresh_received_at: new Date().toISOString() } } };
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? current
      : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: false } : otherwise(endpoint));
    mount("/sources");
    await enterReadings();
    const catalogue = within(screen.getByRole("navigation", { name: "Catalogue" }));
    await catalogue.findByRole("button", { name: "Relative humidity, preview" });
    const location = screen.getByTestId("location").textContent;
    const toggle = catalogue.getByRole("button", { name: "Only readings with data" });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(catalogue.getByRole("button", { name: "Air temperature, preview" })).toBeTruthy();
    expect(catalogue.queryByRole("button", { name: "Relative humidity, preview" })).toBeNull();
    expect(screen.getByTestId("location").textContent).toBe(location);
    await waitFor(() => expect(loadExplorerPreferences(1).reportedOnly).toBe(true));
    const search = catalogue.getByRole("searchbox", { name: "Search catalogue" });
    fireEvent.change(search, { target: { value: "Relative humidity" } });
    await catalogue.findByText("No matches have sent data.");
    fireEvent.click(catalogue.getByRole("button", { name: "Show all topics" }));
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    expect((search as HTMLInputElement).value).toBe("Relative humidity");
    expect(await catalogue.findByRole("button", { name: "Relative humidity, preview" })).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe(location);
    expect(apiUtils.put).not.toHaveBeenCalled();
    expect(apiUtils.post).not.toHaveBeenCalledWith("/v1/live/views", expect.anything(), expect.anything());
  });

  it("keeps sibling topics in the live preview when one topic is selected", async () => {
    vi.mocked(apiUtils.post).mockImplementation(async endpoint => endpoint === "/v1/live/views"
      ? { view_id: "lease", measurements: { sequence: 0, brokers: [], readings: [] } } : {});
    mount("/?reading=temperature");
    await loaded();
    fireEvent.click(await screen.findByRole("button", { name: "View live" }));
    await waitFor(() => expect(apiUtils.post).toHaveBeenCalledWith("/v1/live/views",
      expect.objectContaining({ reading_ids: ["humidity", "temperature"] }), expect.anything()));
  });

  it("identifies stale inputs separately from a current runtime heartbeat", async () => {
    const monitor = service();
    monitor.operational_status.activity = {
      stale_after_seconds: { temperature: 30 }, last_input_at: "2026-10-11T10:00:00Z",
      last_inference_at: "2026-10-11T09:59:00Z", stale_reading_ids: ["temperature"],
      missing_reading_ids: [], inputs_stalled: true, inference_stalled: true,
      persistence_stalled: false,
    };
    withServices([monitor]);
    mount("/?service=service-one");
    const details = await screen.findByRole("region", { name: "Monitor details" });
    expect(within(details).getByText("No recent inputs")).toBeTruthy();
    expect(within(details).getByText("Stale inputs: Air temperature")).toBeTruthy();
    expect(within(details).getByText("Inputs count as stale after: Air temperature 30 s.")).toBeTruthy();
    expect(within(details).getByText("Last inference")).toBeTruthy();
    expect(within(details).getByText("Last evidence saved")).toBeTruthy();
  });

  it("leaves activity and coverage out while a monitor watches without gaps", async () => {
    const monitor = service();
    monitor.operational_status.activity = {
      stale_after_seconds: {}, last_input_at: "2026-10-11T10:00:00Z", last_inference_at: "2026-10-11T10:00:00Z",
      stale_reading_ids: [], missing_reading_ids: [], inputs_stalled: false, inference_stalled: false, persistence_stalled: false,
    };
    monitor.operational_status.coverage = {
      delivery: "best_effort", has_gaps: false, received_message_count: 1100, dropped_message_count: 0,
      dropped_by_reason: {}, possible_gap_count: 0, last_gap_at: null, last_gap_reason: null,
    };
    withServices([monitor]);
    mount("/?service=service-one");
    const details = await screen.findByRole("region", { name: "Monitor details" });
    expect(within(details).queryByText("Monitoring activity")).toBeNull();
    expect(within(details).queryByText("Coverage")).toBeNull();
  });

  it("reports missing monitoring coverage after traffic has resumed", async () => {
    const monitor = service();
    monitor.operational_status.coverage = {
      delivery: "best_effort", has_gaps: true, received_message_count: 1100,
      dropped_message_count: 100, dropped_by_reason: { rate_limit: 100 },
      possible_gap_count: 1, last_gap_at: "2026-10-11T10:00:00Z",
      last_gap_reason: "rate_limit",
    };
    withServices([monitor]);
    mount("/?service=service-one");
    const details = await screen.findByRole("region", { name: "Monitor details" });
    expect(within(details).getByText("Coverage gap")).toBeTruthy();
    expect(within(details).getByText("Delivery is best effort. Missing observations cannot be replayed.")).toBeTruthy();
    expect(within(details).getByText("rate limit: 100")).toBeTruthy();
    expect(within(details).getByRole("alert").textContent).toContain("Monitoring coverage has gaps");
  });

  it("keeps the catalogue's search when a source opens and Sources shows again, and workspace links drop the source", async () => {
    withServices([service(), { ...service("other", "Other service"), reading_ids: [] }]);
    const { router } = mount("/sources");
    await openCatalogue();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search catalogue" }), { target: { value: "Room station" } });
    fireEvent.click(await screen.findByRole("button", { name: "Room station, open" }));
    // Selecting a catalogue item opens the unified Source page with its Monitoring, Recording and Anomalies tabs.
    expect(router.state.location.pathname).toBe("/sources");
    await screen.findByRole("link", { name: "Room climate" });
    expect(screen.queryByRole("link", { name: "Other service" })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "Catalogue" })).toBeNull();
    // Switching sub-tabs on the Source page stays sticky across catalogue selections.
    fireEvent.click(screen.getByRole("tab", { name: "Recording" }));
    expect(await screen.findByRole("region", { name: "Device readings" })).toBeTruthy();
    expect(new URLSearchParams(router.state.location.search).get("tab")).toBe("recording");
    backToSources();
    expect((await screen.findByRole("searchbox", { name: "Search catalogue" }) as HTMLInputElement).value).toBe("Room station");
    expect(screen.getByRole("list", { name: "Search results" })).toBeTruthy();
    // Workspace links return to fleet-wide overviews without carrying ?source=.
    for (const [section, heading, path] of [
      ["Reporting", "Reporting", "/anomalies"],
      ["Monitoring", "Monitoring", "/"],
      ["Sources", "Sources", "/sources"],
    ] as const) {
      fireEvent.click(within(screen.getByRole("navigation", { name: "Workspace" })).getByRole("link", { name: section }));
      await screen.findByRole("heading", { name: heading, level: 1 });
      expect(router.state.location.pathname).toBe(path);
      expect(new URLSearchParams(router.state.location.search).has("source")).toBe(false);
    }
    expect((screen.getByRole("searchbox", { name: "Search catalogue" }) as HTMLInputElement).value).toBe("Room station");
    expect(vi.mocked(apiUtils.get).mock.calls.filter(([path]) => path === "/v1/catalogue")).toHaveLength(1);
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("switches through the upper-left links and restores the inspected monitor", async () => {
    withServices([service()]);
    const router = makeRouter("/?service=service-one");
    render(<RouterProvider router={router} />);
    await screen.findByRole("region", { name: "Monitor details" });
    const workspaces = within(screen.getByRole("navigation", { name: "Workspace" }));
    expect(workspaces.getByRole("link", { name: "Monitoring" }).getAttribute("aria-current")).toBe("page");
    fireEvent.click(workspaces.getByRole("link", { name: "Sources" }));
    await screen.findByRole("main", { name: "Sources workspace" });
    const sourcesNavigation = within(screen.getByRole("navigation", { name: "Workspace" }));
    expect(sourcesNavigation.getByRole("link", { name: "Sources" }).getAttribute("aria-current")).toBe("page");
    const back = sourcesNavigation.getByRole("link", { name: "Monitoring" });
    expect(back.getAttribute("href")).toBe("/?service=service-one");
    fireEvent.click(back);
    await screen.findByRole("region", { name: "Monitor details" });
    expect(router.state.location.search).toBe("?service=service-one");
    expect(document.title).toBe("Room climate – Monitoring – Aberration");
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("names the service section and restores it after settings and browser navigation", async () => {
    withServices([service()]);
    const { router } = mount("/?service=service-one&tab=configuration");
    await screen.findByRole("region", { name: "Monitor details" });
    expect(document.title).toBe("Room climate – Configuration – Monitoring – Aberration");
    await act(async () => { await router.navigate("/?service=service-one&tab=configuration&settings=preferences"); });
    await screen.findByRole("dialog", { name: "Settings" });
    expect(document.title).toBe("Appearance – Settings – Aberration");
    fireEvent.click(screen.getByRole("button", { name: "Close settings" }));
    await waitFor(() => expect(document.title).toBe("Room climate – Configuration – Monitoring – Aberration"));
    fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
    expect(document.title).toBe("Room climate – Monitoring – Aberration");
    await act(async () => { await router.navigate(-1); });
    expect(document.title).toBe("Room climate – Configuration – Monitoring – Aberration");
  });

  it("enables service setup when recording is acknowledged after a Sources detour", async () => {
    const saved = snapshot();
    saved.runtime.collection!.status = "applying";
    saved.runtime.bindings!.temperature!.policy = { mode: "sample", interval_seconds: 10 };
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? saved
      : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: true }
      : otherwise(endpoint));
    vi.mocked(apiUtils.post).mockImplementation(async endpoint => endpoint === "/v1/recording/status"
      ? { revision: saved.revision, runtime: { ...saved.runtime, collection: { revision: 1, status: "applied" } } }
      : endpoint === "/v1/pipelines/validate" ? { valid: true, issues: [], features: {} } : {});
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    mount("/?create=monitoring&reading=temperature");
    await screen.findByText(/Waiting for recording settings to apply\./);
    expect(screen.getByRole("button", { name: "Start monitoring" })).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    await waitFor(() => expect(screen.queryByText(/Waiting for recording settings to apply\./)).toBeNull());
    expect(apiUtils.post).toHaveBeenCalledWith("/v1/recording/status", { reading_ids: ["temperature", "humidity"] }, expect.anything());
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("opens a recorded reading without requiring Connect or creating a preview lease", async () => {
    const saved = snapshot();
    saved.runtime.bindings!.temperature!.policy = { mode: "sample", interval_seconds: 10 };
    saved.runtime.mode = "collection";
    saved.runtime.ingress = { status: "applied", revision: 1, sources: { broker: { state: "connected" } } };
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? saved
      : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: false }
      : otherwise(endpoint));
    mount();
    const preview = await selectTemperature();
    expect(within(preview).getByRole("status").textContent).toBe("Waiting");
    expect(screen.queryByRole("button", { name: "View live" })).toBeNull();
    expect(vi.mocked(apiUtils.post).mock.calls.some(([endpoint]) => endpoint === "/v1/live/views")).toBe(false);
    expect(within(preview).queryByRole("button", { name: "Copy to Designs" })).toBeNull();
  });
  it("copies the previewed reading into the Dojo for members who may use it", async () => {
    auth.permissions = [...everything, "use_dojo"];
    mount();
    const preview = await selectTemperature();
    fireEvent.click(within(preview).getByRole("button", { name: "Copy to Designs" }));
    const dialog = await screen.findByRole("dialog", { name: "Copy recorded readings" });
    const readings = within(dialog).getByRole("group", { name: /^Readings/ });
    expect(within(readings).getAllByRole("checkbox").map(item => item.closest("label")?.textContent)).toEqual(["Air temperature"]);
    expect((within(dialog).getByRole("textbox", { name: "Name" }) as HTMLInputElement).placeholder).toBe("Air temperature");
  });
  it("shows monitors by default without starting telemetry or enabling collection, and keeps service selection in the URL", async () => {
    withServices([service()]); mount();
    fireEvent.click(await screen.findByRole("link", { name: "Room climate" }));
    expect(await screen.findByRole("region", { name: "Monitor details" })).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("?service=service-one");
    expect(apiUtils.get).toHaveBeenCalledWith("/v1/monitors/service-one", expect.anything());
    expect(vi.mocked(apiUtils.get).mock.calls.some(([path]) => path.includes("/data?") || path.includes("/evidence/"))).toBe(false);
    expect(apiUtils.post).not.toHaveBeenCalled(); expect(apiUtils.put).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "View live" })).toBeNull();
  });

  it("searches service inputs and scopes a catalogue branch's monitors to that branch", async () => {
    withServices([service(), { ...service("other", "Other service"), reading_ids: [] }]); mount();
    await screen.findByRole("link", { name: "Other service" });
    fireEvent.change(screen.getByRole("searchbox", { name: "Search monitors" }), { target: { value: "temperature" } });
    expect(screen.getByRole("link", { name: "Room climate" })).toBeTruthy(); expect(screen.queryByRole("link", { name: "Other service" })).toBeNull();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search monitors" }), { target: { value: "" } });
    await enterReadings();
    // Choosing a branch row opens its canonical Source page, which lists only the branch's monitors.
    fireEvent.click(screen.getByRole("button", { name: "weather, open" }));
    await screen.findByRole("region", { name: "Topic path preview" });
    expect(screen.queryByRole("link", { name: "Other service" })).toBeNull();
    fireEvent.click(within(screen.getByRole("navigation", { name: "Workspace" })).getByRole("link", { name: "Monitoring" }));
    expect(await screen.findByRole("link", { name: "Other service" })).toBeTruthy();
  });

  it("lists services needing attention first and counts each filter", async () => {
    const failed = service("failed", "Zone sensors");
    failed.operational_status = { ...failed.operational_status, stage: "failed" };
    withServices([service("b", "Boiler"), failed, service("a", "Attic")]); mount();
    await screen.findByRole("link", { name: "Zone sensors" });
    const names = screen.getAllByRole("link").map(link => link.textContent).filter(name => ["Attic", "Boiler", "Zone sensors"].includes(name ?? ""));
    expect(names).toEqual(["Zone sensors", "Attic", "Boiler"]);
    const filters = within(screen.getByLabelText("Filter monitors"));
    expect(filters.getByRole("button", { name: "All 3" })).toBeTruthy();
    expect(filters.getByRole("button", { name: "Watching 2" })).toBeTruthy();
    expect(filters.getByRole("button", { name: "Attention 1" }).querySelector(".mn-filter-count.is-alert")).toBeTruthy();
  });

  it("shows each monitor's place, readings, phase and alarms without status filler", async () => {
    const watching = { ...service("service-watch", "Climate watch"), reading_ids: ["temperature", "humidity"], alarms_24h: 2, last_alarm_at: new Date().toISOString() };
    const silent = service("service-silent", "Silent climate");
    silent.operational_status = { ...silent.operational_status, activity: { stale_after_seconds: {}, missing_reading_ids: [], stale_reading_ids: ["temperature"],
      inputs_stalled: true, inference_stalled: false, persistence_stalled: false } };
    const calibrating = service("service-calibrate", "Calibrating climate");
    calibrating.operational_status = { ...calibrating.operational_status, stage: "collecting_calibration", progress: { current: 340, target: 500 } };
    withServices([watching, silent, calibrating]); mount();
    const row = (name: string) => screen.getByRole("link", { name }).closest<HTMLElement>("[role=row]")!;
    await screen.findByRole("link", { name: "Climate watch" });
    expect(within(row("Climate watch")).getByText("Room station · Building broker", { selector: ".mn-service-place" })).toBeTruthy();
    expect(within(row("Climate watch")).getByText("Relative humidity")).toBeTruthy();
    expect(within(row("Climate watch")).getByText("Watching")).toBeTruthy();
    expect(row("Climate watch").querySelector(".mn-alarm-count")?.textContent).toBe("2");
    expect(within(row("Silent climate")).getByText("No value from Air temperature", { selector: ".mn-problem" })).toBeTruthy();
    expect(within(row("Calibrating climate")).getByText("340 / 500")).toBeTruthy();
    expect(screen.queryByText(/^Reported/)).toBeNull();
    expect(screen.queryByText(/^\d+ readings?$/)).toBeNull();
  });

  it("says the anomalies of pinned readings and collections to assistive technology", async () => {
    withServices([{ ...service("service-watch", "Climate watch"), reading_ids: ["humidity"], alarms_24h: 2, last_alarm_at: new Date().toISOString() }]);
    favouritesServer().push({ kind: "reading", id: "humidity" });
    mount();
    const pinned = await screen.findByRole("region", { name: "Pinned" });
    const reading = await within(pinned).findByRole("button", { name: "Relative humidity, 2 anomalies" });
    expect(reading.getAttribute("aria-describedby")).toBeTruthy();
  });

  it("saves service favourites to the account, shows pinned monitors in the sidebar, and quietly saves display names", async () => {
    const saved = [service()]; withServices(saved);
    const starred = favouritesServer();
    vi.mocked(apiUtils.patch).mockImplementation(async (_path, payload) => { saved[0] = { ...saved[0]!, ...(payload as { display_name: string }) }; return {}; });
    const view = mount();
    fireEvent.click(await screen.findByRole("button", { name: "Pin Room climate" }));
    await waitFor(() => expect(starred).toEqual([{ kind: "monitor", id: "service-one" }]));
    fireEvent.click(screen.getByRole("button", { name: "Pinned 1" }));
    fireEvent.click(screen.getByRole("link", { name: "Room climate" }));
    const details = await screen.findByRole("region", { name: "Monitor details" });
    // The service names its page; the rename control inside keeps its own label.
    expect(within(details).getByRole("heading", { level: 1, name: "Room climate" })).toBeTruthy();
    fireEvent.click(within(details).getByRole("button", { name: "Rename monitor" }));
    fireEvent.change(within(details).getByRole("textbox", { name: "Rename monitor" }), { target: { value: "Climate monitor" } });
    fireEvent.blur(within(details).getByRole("textbox", { name: "Rename monitor" }));
    await waitFor(() => expect(within(details).getByRole("button", { name: "Rename monitor" }).textContent).toBe("Climate monitor"));
    expect(apiUtils.patch).toHaveBeenCalledExactlyOnceWith("/v1/monitors/service-one", { display_name: "Climate monitor" });
    expect(screen.queryByText("Name saved.")).toBeNull(); expect(saved[0]?.id).toBe("service-one");
    view.unmount(); mount();
    expect(await screen.findByRole("link", { name: "Climate monitor" })).toBeTruthy();
    expect((await screen.findByRole("button", { name: "Pinned 1" })).getAttribute("aria-pressed")).toBe("true");
    // Pinned monitors appear under Pinned in the sidebar and open directly into Monitoring.
    const pinned = await screen.findByRole("region", { name: "Pinned" });
    fireEvent.click(within(pinned).getByRole("button", { name: "Climate monitor" }));
    expect(await screen.findByRole("region", { name: "Monitor details" })).toBeTruthy();
  });

  it("opens input setup from a stable reading ID but keeps collection off until explicitly applied", async () => {
    withServices([]); mount("/?create=monitoring&reading=temperature");
    const setup = await screen.findByRole("region", { name: "Monitoring workbench" });
    expect(within(setup).getByRole("button", { name: "Choose monitoring inputs" }).textContent).toContain("Room station");
    expect(within(setup).getByRole("link", { name: "Turn on recording in Sources" })).toBeTruthy();
    expect(vi.mocked(apiUtils.post).mock.calls.filter(([endpoint]) => endpoint !== "/v1/pipelines/validate")).toEqual([]);
    expect(apiUtils.put).not.toHaveBeenCalled();
  });
});

describe("hierarchical explorer workspace", () => {
  it("remembers sidebar width across reloads while keeping the selected reading and catalogue intact", async () => {
    const first = mount();
    const preview = await selectTemperature();
    fireEvent.keyDown(screen.getByRole("separator", { name: "Resize sidebar" }), { key: "ArrowRight", shiftKey: true });
    expect(screen.getByRole("region", { name: "Reading preview" })).toBe(preview);
    await waitFor(() => expect(loadExplorerPreferences(1).sidebarWidth).toBe(328));
    expect(vi.mocked(apiUtils.get).mock.calls.filter(([endpoint]) => endpoint === "/v1/catalogue")).toHaveLength(1);
    expect(apiUtils.put).not.toHaveBeenCalled();
    first.unmount();
    mount();
    await loaded();
    const edge = screen.getByRole("separator", { name: "Resize sidebar" });
    expect(edge.getAttribute("aria-valuenow")).toBe("328");
    fireEvent.click(screen.getByRole("button", { name: "Hide sidebar" }));
    expect(screen.queryByRole("separator")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show sidebar" }));
    fireEvent.doubleClick(screen.getByRole("separator", { name: "Resize sidebar" }));
    await waitFor(() => expect(loadExplorerPreferences(1).sidebarWidth).toBe(264));
  });

  it("opens a generic entity from its stable-ID directory link and clears the link when selecting a reading", async () => {
    mount("/?entity=station");
    expect(await screen.findByRole("region", { name: "Device preview" })).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("?entity=station");
    await enterReadings();
    fireEvent.click(await screen.findByRole("button", { name: "Air temperature, preview" }));
    expect(await screen.findByRole("region", { name: "Reading preview" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Device preview" })).toBeNull();
    expect(new URLSearchParams(screen.getByTestId("location").textContent ?? "").has("entity")).toBe(false);
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("closes a linked entity without reopening it and reports missing stable IDs honestly", async () => {
    const view = mount("/?entity=station");
    await screen.findByRole("region", { name: "Device preview" });
    fireEvent.click(screen.getByRole("button", { name: "Sources" }));
    expect(new URLSearchParams(screen.getByTestId("location").textContent ?? "").has("entity")).toBe(false);
    expect(screen.queryByRole("region", { name: "Device preview" })).toBeNull();
    view.unmount();
    mount("/?entity=missing");
    expect(await screen.findByText("Device not found.")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Device preview" })).toBeNull();
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("provides application and account navigation without leaving catalogue changes or starting telemetry", async () => {
    mount(); await loaded();
    expect(screen.queryByRole("link", { name: /Dashboard/ })).toBeNull();
    const workspaces = within(screen.getByRole("navigation", { name: "Workspace" }));
    for (const [label, path] of [["Monitoring", "/"], ["Sources", "/sources"], ["Reporting", "/anomalies"]]) {
      expect(workspaces.getByRole("link", { name: label }).getAttribute("href")).toBe(path);
    }
    expect(workspaces.getByRole("link", { name: "Monitoring" }).getAttribute("aria-current")).toBe("page");
    fireEvent.keyDown(screen.getByRole("button", { name: "Account menu" }), { key: "Enter" });
    expect(screen.getByRole("menuitem", { name: "Settings" }).getAttribute("aria-haspopup")).toBe("dialog");
    expect(screen.queryByRole("menuitem", { name: "Monitoring" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Entities" })).toBeNull();
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("loads the saved system and keeps the open branches when a reading is opened and closed", async () => {
    mount("/sources");
    expect(screen.getByText("Loading catalogue…")).toBeTruthy();
    await enterReadings();
    expect(screen.queryByRole("region", { name: "Reading preview" })).toBeNull();
    expect(screen.getByRole("button", { name: "Relative humidity, preview" })).toBeTruthy();
    expect(vi.mocked(apiUtils.get).mock.calls.filter(([path]) => path === "/v1/catalogue")).toHaveLength(1);
    expect(apiUtils.get).toHaveBeenCalledWith("/v1/monitors/overview", expect.anything());
    expect(apiUtils.put).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Air temperature, preview" }));
    expect(await screen.findByRole("region", { name: "Reading preview" })).toBeTruthy();
    backToSources();
    // The tree is as it was left.
    expect(await screen.findByRole("button", { name: "Air temperature, preview" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Collapse weather" }));
    expect(screen.getByRole("button", { name: "weather, open" }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("button", { name: "Air temperature, preview" })).toBeNull();
    fireEvent.click(within(screen.getByRole("navigation", { name: "Workspace" })).getByRole("link", { name: "Monitoring" }));
    expect(await screen.findByRole("heading", { name: "No monitors" })).toBeTruthy();
  });

  it("preserves search while inspecting a reading and renames through the revisioned API", async () => {
    mount("/sources"); await openCatalogue();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search catalogue" }), { target: { value: "Air temperature" } });
    fireEvent.click(await screen.findByRole("button", { name: "Air temperature, preview" }));
    const preview = await screen.findByRole("region", { name: "Reading preview" });
    fireEvent.click(within(preview).getByRole("button", { name: "Rename reading" }));
    const input = within(preview).getByRole("textbox", { name: "Rename reading" });
    fireEvent.change(input, { target: { value: "Room temperature" } });
    fireEvent.blur(input);
    await waitFor(() => expect(within(preview).getByRole("button", { name: "Rename reading" }).textContent).toBe("Room temperature"));
    // The tab title is set in an effect, which runs after the render that renames the button.
    await waitFor(() => expect(document.title).toBe("Room temperature – Sources – Aberration"));
    expect(apiUtils.put).toHaveBeenCalledOnce();
    const request = vi.mocked(apiUtils.put).mock.calls[0]!;
    expect(request[0]).toBe("/v1/catalogue");
    expect(request[1]).toMatchObject({ expected_revision: 7 });
    expect((request[1] as { document: SystemDocument }).document.readings.find((stream) => stream.id === "temperature"))
      .toMatchObject({ id: "temperature", label: "Room temperature", topic: "weather/temperature" });
    expect((request[1] as { document: SystemDocument }).document.groups).toEqual(fixture().groups);
    backToSources();
    expect(await screen.findByRole("searchbox", { name: "Search catalogue" })).toHaveProperty("value", "Air temperature");
  });

  it("narrows the tree to a collection from the catalogue filter without personal groups", async () => {
    mount("/sources"); await openCatalogue();
    expect(screen.queryByText("Favorites")).toBeNull();
    expect(screen.queryByText("Personal groups")).toBeNull();
    expect(screen.queryByRole("button", { name: "Manage personal groups" })).toBeNull();
    const location = screen.getByTestId("location").textContent;
    const filterButton = screen.getByRole("button", { name: "Filter by collection" });
    fireEvent.click(filterButton);
    const roof = within(await screen.findByRole("dialog", { name: "Collections" })).getByRole("button", { name: "Show collection Roof" });
    fireEvent.click(roof);
    // Applying a collection narrows the tree to its members; it does not choose a source.
    expect(filterButton.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("location").textContent).toBe(location);
    expect(screen.queryByRole("button", { name: "Building broker, open" })).toBeNull();
    expect(screen.getByRole("button", { name: "Room station, open" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Air temperature, preview" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Air temperature, preview" }));
    const preview = await screen.findByRole("region", { name: "Reading preview" });
    expect(within(preview).queryByText("Personal groups")).toBeNull();
    expect(within(preview).queryByRole("button", { name: "Create personal group" })).toBeNull();
    backToSources();
    // The reading is a member itself and also inside its member station, which opened to reveal it.
    expect(await screen.findAllByRole("button", { name: "Air temperature, preview" })).toHaveLength(2);
    await waitFor(() => expect(loadExplorerPreferences(1).collection).toBe("roof"));
    expect(apiUtils.put).not.toHaveBeenCalled();

    await openCatalogueSettings();
    const dialog = await screen.findByRole("dialog", { name: "Settings" });
    expect(within(dialog).queryByRole("button", { name: "Export workspace" })).toBeNull();
    const contents = JSON.stringify(fixture());
    const file = new File([], "catalogue.json", { type: "application/json" });
    Object.defineProperty(file, "text", { value: async () => contents });
    fireEvent.change(await screen.findByLabelText("Catalogue file"), { target: { files: [file] } });
    fireEvent.click(await screen.findByRole("button", { name: "Replace saved catalogue" }));
    await screen.findByText("Catalogue imported and saved.");
    await waitFor(() => expect(loadExplorerPreferences(1)).toMatchObject({ expanded: [] }));
    expect(loadExplorerPreferences(1).collection).toBeUndefined();
    expect(apiUtils.put).toHaveBeenCalledOnce();
  });

  it("restores navigation after reload and isolates it when the account changes", async () => {
    const first = mount("/sources"); await enterReadings();
    const topic = Array.from(buildNavigationIndex(fixture()).nodes.values()).find((node) => node.topic === "weather")!;
    await waitFor(() => expect(loadExplorerPreferences(1).expanded).toContain(topic.key));
    first.unmount();
    const second = mount("/sources");
    expect(await screen.findByRole("button", { name: "Air temperature, preview" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Building broker, open" }).getAttribute("aria-expanded")).toBe("true");
    auth.userId = 2;
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? snapshot({ ...fixture(), label: "Other account" }) : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: false } : otherwise(endpoint));
    second.rerender(<RouterProvider router={makeRouter("/sources")} />);
    expect(await screen.findByRole("button", { name: "Building broker, open" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Air temperature, preview" })).toBeNull();
    expect(loadExplorerPreferences(1).expanded).toContain(topic.key);
    expect(loadExplorerPreferences(2).expanded ?? []).not.toContain(topic.key);
  });

  it("shows an honest signed-out state and does not fetch or enable catalogue changes", async () => {
    auth.userId = null; auth.isAuthenticated = false;
    // Signed out, the application menu only offers sign-in; the catalogue section still opens by link.
    mount("/?settings=catalogue");
    expect(screen.getByText(/Sign in to load the catalogue/)).toBeTruthy();
    expect(apiUtils.get).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "View live" })).toBeNull();
    const dialog = await screen.findByRole("dialog", { name: "Settings" });
    await waitFor(() => expect((within(dialog).getByRole("button", { name: "Import JSON" }) as HTMLButtonElement).disabled).toBe(true));
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("lists the running services to a demo visitor, read only", async () => {
    auth.userId = null; auth.isAuthenticated = false; auth.isGuest = true; auth.permissions = [];
    withServices([service()]);
    mount();
    expect(await screen.findByRole("link", { name: "Room climate" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Create" })).toBeNull();
  });

  it("lets read-only users inspect signals without structural controls", async () => {
    auth.permissions = [];
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? snapshot(fixture(), 7, false) : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: false } : otherwise(endpoint));
    mount();
    const preview = await selectTemperature();
    expect(within(preview).queryByRole("button", { name: "Rename reading" })).toBeNull();
    expect(within(preview).queryByRole("button", { name: "Edit structure" })).toBeNull();
    expect(within(preview).queryByText("Personal groups")).toBeNull();
    expect((screen.getByRole("button", { name: "View live" }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByRole("button", { name: "Create monitor" })).toBeNull();
    expect(apiUtils.put).not.toHaveBeenCalled();
  });

  it("offers monitor creation to a role that manages monitors but not sources", async () => {
    auth.permissions = ["manage_monitors"];
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? snapshot(fixture(), 7, false) : endpoint.startsWith("/v1/monitors/overview") ? { monitors: [], authoring_enabled: false } : otherwise(endpoint));
    mount();
    const preview = await selectTemperature();
    expect(within(preview).queryByRole("button", { name: "Rename reading" })).toBeNull();
    expect(await screen.findByRole("button", { name: "Create monitor" })).toBeTruthy();
  });

  it("uses a mobile drawer for the workspaces, closes it on the way to Sources and restores trigger focus", async () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
    mount();
    expect(screen.queryByRole("separator")).toBeNull();
    const trigger = screen.getByRole("button", { name: "Show sidebar" });
    fireEvent.click(trigger);
    const drawer = await screen.findByRole("dialog", { name: "Navigation" });
    expect(within(drawer).queryByRole("navigation", { name: "Catalogue" })).toBeNull();
    fireEvent.click(within(drawer).getByRole("link", { name: "Sources" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Navigation" })).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
    await enterReadings();
    fireEvent.click(screen.getByRole("button", { name: "Air temperature, preview" }));
    expect(await screen.findByRole("region", { name: "Reading preview" })).toBeTruthy();
    fireEvent.click(trigger);
    await screen.findByRole("dialog", { name: "Navigation" });
    fireEvent.click(screen.getByRole("button", { name: "Close navigation" }));
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it("moves through the tree with arrow keys, opening and closing branches without choosing them", async () => {
    mount("/sources"); await openCatalogue();
    const location = screen.getByTestId("location").textContent;
    const broker = screen.getByRole("button", { name: "Building broker, open" });
    act(() => broker.focus());
    fireEvent.keyDown(broker, { key: "ArrowRight" });
    expect(broker.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(broker);
    fireEvent.keyDown(broker, { key: "ArrowRight" });
    const station = screen.getByRole("button", { name: "Room station, open" });
    await waitFor(() => expect(document.activeElement).toBe(station));
    fireEvent.keyDown(station, { key: "ArrowRight" });
    fireEvent.keyDown(station, { key: "ArrowRight" });
    const branch = screen.getByRole("button", { name: "weather, open" });
    await waitFor(() => expect(document.activeElement).toBe(branch));
    fireEvent.keyDown(branch, { key: "ArrowRight" });
    fireEvent.keyDown(branch, { key: "ArrowDown" });
    const reading = screen.getByRole("button", { name: "Relative humidity, preview" });
    await waitFor(() => expect(document.activeElement).toBe(reading));
    expect(reading.closest("li")?.getAttribute("aria-level")).toBe("4");
    // Only the focused row is a tab stop.
    expect(reading.tabIndex).toBe(0);
    expect(branch.tabIndex).toBe(-1);
    fireEvent.keyDown(reading, { key: "ArrowLeft" });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "weather, open" })));
    fireEvent.keyDown(document.activeElement!, { key: "ArrowLeft" });
    expect(screen.getByRole("button", { name: "weather, open" }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("button", { name: "Relative humidity, preview" })).toBeNull();
    expect(screen.getByTestId("location").textContent).toBe(location);
    const search = screen.getByRole("searchbox", { name: "Search catalogue" });
    search.focus();
    fireEvent.change(search, { target: { value: "Air temperature" } });
    await screen.findByRole("button", { name: "Air temperature, preview" });
    expect(document.activeElement).toBe(search);
    expect(screen.getByTestId("location").textContent).toBe(location);
    // Clearing the search restores the tree as it was left.
    fireEvent.keyDown(search, { key: "Escape" });
    expect(await screen.findByRole("button", { name: "weather, open" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Relative humidity, preview" })).toBeNull();
    expect(apiUtils.put).not.toHaveBeenCalled(); expect(apiUtils.post).not.toHaveBeenCalled();
  });

  it("opens Sources and focuses its search with the global shortcut, also with the sidebar hidden", async () => {
    const { router } = mount(); await loaded();
    fireEvent.click(screen.getByRole("button", { name: "Hide sidebar" }));
    const sidebar = screen.getByRole("complementary", { name: "Sidebar" });
    expect(sidebar.hasAttribute("inert")).toBe(true);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const search = await screen.findByRole("searchbox", { name: "Search catalogue" });
    await waitFor(() => expect(document.activeElement).toBe(search));
    expect(router.state.location.pathname).toBe("/sources");
    expect(sidebar.hasAttribute("inert")).toBe(true);
    fireEvent.change(search, { target: { value: "Relative humidity" } });
    expect(await screen.findByRole("button", { name: "Relative humidity, preview" })).toBeTruthy();
  });

  it("focuses the catalogue search on a phone with the global shortcut, without opening the drawer", async () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
    mount();
    fireEvent.keyDown(window, { key: "k", metaKey: true });
    const search = await screen.findByRole("searchbox", { name: "Search catalogue" });
    await waitFor(() => expect(document.activeElement).toBe(search));
    expect(screen.queryByRole("dialog", { name: "Navigation" })).toBeNull();
  });

  it("leaves an open source for the catalogue with the global shortcut, and keeps the address on the overview", async () => {
    const { router } = mount("/sources?source=reading%3Amissing"); await loaded();
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const search = await screen.findByRole("searchbox", { name: "Search catalogue" });
    await waitFor(() => expect(document.activeElement).toBe(search));
    expect(router.state.location.search).toBe("");
    screen.getByRole("link", { name: "Sources" }).focus();
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    await waitFor(() => expect(document.activeElement).toBe(search));
    expect(router.state.location.pathname).toBe("/sources");
    expect(router.state.historyAction).toBe("REPLACE");
  });

  it("keeps the search focused when the shortcut closes the phone drawer", async () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
    mount(); await waitFor(() => expect(vi.mocked(apiUtils.get).mock.calls.some(([path]) => path === "/v1/catalogue")).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Show sidebar" }));
    await screen.findByRole("dialog", { name: "Navigation" });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Navigation" })).toBeNull());
    const search = await screen.findByRole("searchbox", { name: "Search catalogue" });
    await waitFor(() => expect(document.activeElement).toBe(search));
    await act(async () => { await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))); });
    expect(document.activeElement).toBe(search);
  });

  it("ignores the global shortcut while settings are open", async () => {
    const { router } = mount("/?settings=preferences"); await waitFor(() => expect(vi.mocked(apiUtils.get).mock.calls.some(([path]) => path === "/v1/catalogue")).toBe(true));
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    await act(async () => {});
    expect(router.state.location.pathname).toBe("/");
    expect(router.state.location.search).toBe("?settings=preferences");
  });

  it("imports a reviewed definition with its selected revision and resets navigation after acknowledgement", async () => {
    mount(); await enterReadings();
    await openCatalogueSettings();
    const imported = { ...fixture(), label: "Imported building" };
    fireEvent.change(await screen.findByLabelText("Catalogue file"), { target: { files: [fileFor(imported)] } });
    fireEvent.click(await screen.findByRole("button", { name: "Replace saved catalogue" }));
    await screen.findByText("Catalogue imported and saved.");
    expect(apiUtils.put).toHaveBeenCalledExactlyOnceWith("/v1/catalogue", { expected_revision: 7, document: imported }, expect.anything());
    fireEvent.click(screen.getByRole("button", { name: "Close settings" }));
    expect(await screen.findByRole("button", { name: "Building broker, open" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Air temperature, preview" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Imported building" })).toBeNull();
    await openCatalogueSettings();
    const settings = await screen.findByRole("dialog", { name: "Settings" });
    expect(within(settings).getByText("Imported building")).toBeTruthy();
  });

  it("keeps a conflicted import unsaved and rejects retry against its obsolete baseline", async () => {
    mount(); await loaded();
    await openCatalogueSettings();
    fireEvent.change(await screen.findByLabelText("Catalogue file"), { target: { files: [fileFor({ ...fixture(), label: "My draft" })] } });
    vi.mocked(apiUtils.put).mockRejectedValueOnce(new ApiRequestError("Conflict", 409));
    vi.mocked(apiUtils.get).mockResolvedValue(snapshot({ ...fixture(), label: "Another editor's system" }, 8));
    fireEvent.click(await screen.findByRole("button", { name: "Replace saved catalogue" }));
    await screen.findByText(/The catalogue was not imported/);
    fireEvent.click(screen.getByRole("button", { name: "Replace saved catalogue" }));
    await waitFor(() => expect(apiUtils.put).toHaveBeenCalledOnce());
    expect(screen.queryByText("Catalogue imported and saved.")).toBeNull();
    expect(screen.getAllByText("Another editor's system").length).toBeGreaterThan(0);
    expect(screen.getByText("My draft")).toBeTruthy();
  });
});

describe("reporting", () => {
  const yesterday = () => { const date = new Date(); date.setDate(date.getDate() - 1); date.setHours(12, 0, 0, 0); return date.toISOString(); };
  const labels: Record<string, string> = { temperature: "Air temperature", humidity: "Relative humidity" };
  const reading = (id: string, deviceId: string | null = "station", deviceLabel = "Room station") =>
    ({ device_id: deviceId, device_label: deviceLabel, reading_ids: [id], reading_labels: { [id]: labels[id] ?? id } });
  const reports = (): Alarm[] => [
    alarm({ alarm_id: "new", timestamp: new Date(Date.now() - 1000).toISOString(), ...reading("temperature"), alarm_type: "Temperature spike", value: 0.0005 }),
    alarm({ alarm_id: "old", timestamp: yesterday(), ...reading("humidity"), alarm_type: "Humidity drift", value: 0.02 }),
  ];
  /** Stands in for the server: it applies the reading and p-value filters. */
  const answer = (items: Alarm[], query: AlarmQuery): AlarmPage => {
    const matches = items.filter(item => (!query.reading_id || item.reading_ids.includes(query.reading_id))
      && (query.max_p_value == null || item.value <= query.max_p_value));
    return {
      items: matches, next: null, unknown_reading_ids: [],
      summary: { count: matches.length, devices: new Set(matches.map(item => item.device_label)).size, latest: matches[0]?.timestamp ?? null },
      readings: items.flatMap(item => item.reading_ids.map(id => ({ reading_id: id, device_id: item.device_id,
        device_label: item.device_label, label: item.reading_labels[id]!, count: 1 }))),
    };
  };
  function withReports(items = reports(), document = fixture()) {
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? snapshot(document) : otherwise(endpoint));
    vi.mocked(apiUtils.post).mockImplementation(async (endpoint, query) =>
      endpoint === "/v1/alarms/query" ? answer(items, query as AlarmQuery)
        : endpoint === "/v1/alarms/deletion-preview" ? { token: 'reviewed', count: 1, expires_at: new Date(Date.now() + 600_000).toISOString() }
        : { count: 1 });
  }

  it("groups events by day under catalogue labels and narrows them with filters", async () => {
    const items = reports();
    withReports(items); mount("/anomalies");
    const events = await screen.findByRole("region", { name: "Anomaly events" });
    await within(events).findByText("Temperature spike");
    expect(vi.mocked(apiUtils.get).mock.calls.map(([endpoint]) => endpoint)
      .filter(endpoint => endpoint.startsWith("/v1/alarms"))).toEqual([]);
    expect(vi.mocked(apiUtils.post).mock.lastCall?.slice(0, 2)).toEqual(["/v1/alarms/query", { limit: 500 }]);
    const days = within(events).getAllByRole("rowgroup").map(group => group.querySelector(".rp-day th")?.textContent).filter(Boolean);
    expect(days).toEqual(items.map(item => formatDay(item.timestamp)));
    // Alarms read under catalogue names, newest first.
    const rows = events.querySelectorAll(".rp-row");
    expect([...rows].map(row => row.querySelector(".rp-type > a")?.textContent)).toEqual(["Temperature spike", "Humidity drift"]);
    expect(rows[0]?.querySelector(".rp-source-link")?.textContent).toBe("Room station");
    expect(rows[0]?.querySelector(".rp-reading-links")?.textContent).toBe("Air temperature");
    expect(rows[0]?.querySelector(".rp-signal")?.textContent).toBe("p 0.0005");
    expect(screen.getByText(/^Latest ·/).textContent).toBe("Latest · now");
    expect(screen.getByText("1 device")).toBeTruthy();
    expect(screen.getByText(/^Latest ·/).querySelector('time')?.title).toBeTruthy();
    fireEvent.change(within(events).getByRole("combobox", { name: "p-value" }), { target: { value: "0.001" } });
    await waitFor(() => expect(within(events).getByRole("status").textContent).toBe("1 event"));
    expect(vi.mocked(apiUtils.post).mock.lastCall?.[1]).toEqual({ limit: 500, max_p_value: 0.001 });
    expect(within(events).queryByText("Humidity drift")).toBeNull();
    fireEvent.change(within(events).getByRole("combobox", { name: "Reading" }), { target: { value: "humidity" } });
    expect(await within(events).findByText("No events match this scope and these filters.")).toBeTruthy();
    expect(vi.mocked(apiUtils.post).mock.lastCall?.[1]).toEqual({
      limit: 500, max_p_value: 0.001, reading_id: "humidity" });
    fireEvent.click(within(events).getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(within(events).getByRole("status").textContent).toBe("2 events"));
  });

  it("loads older events with the cursor of the same query", async () => {
    const [newest, older] = reports();
    const cursor = { timestamp: newest!.timestamp, alarm_id: newest!.alarm_id };
    vi.mocked(apiUtils.get).mockImplementation(async endpoint => endpoint === "/v1/catalogue" ? snapshot() : otherwise(endpoint));
    vi.mocked(apiUtils.post).mockImplementation(async (_endpoint, query) => {
      const page = answer([newest!, older!], {});
      return (query as AlarmQuery).before
        ? { ...page, items: [older!], next: null }
        : { ...page, items: [newest!], next: cursor };
    });
    mount("/anomalies");
    const more = await screen.findByRole("button", { name: "Load older events (1 more)" });
    fireEvent.click(more);
    expect(await screen.findByText("Humidity drift")).toBeTruthy();
    expect(screen.getByText("Temperature spike")).toBeTruthy();
    expect(vi.mocked(apiUtils.post).mock.lastCall?.[1]).toEqual({ limit: 500, before: cursor });
    expect(screen.queryByRole("button", { name: /Load older events/ })).toBeNull();
  });

  it("leaves alarm deletion to roles that manage alarms", async () => {
    auth.permissions = ["manage_monitors"];
    withReports();
    mount("/anomalies");
    await screen.findByText("Temperature spike");
    const [menu] = screen.getAllByRole("button", { name: /^Actions for Room station at / });
    fireEvent.keyDown(menu!, { key: "Enter" });
    expect(screen.getAllByRole("menuitem").map(item => item.textContent)).toEqual(["Copy anomaly link", "Filter to Room station"]);
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Delete all matching' })).toBeNull();
  });

  it("names devices and brokers, labels readings by device, and opens each one's details", async () => {
    const document = fixture();
    // Readings of the broker without a device.
    document.readings.push(...["wind", "rain"].map(id => ({ id, label: id === "wind" ? "Wind" : "Rain", broker_id: "broker",
      topic: `weather/${id}`, value_type: "number" as const, category: "Environment" })));
    const items = [...reports(), alarm({ alarm_id: "gust", timestamp: yesterday(), device_id: null, device_label: "Building broker",
      reading_ids: ["wind", "rain"], reading_labels: { wind: "Wind", rain: "Rain" }, alarm_type: "Gust", multivariate: true })];
    withReports(items, document);
    const { router } = mount("/anomalies");
    const events = await screen.findByRole("region", { name: "Anomaly events" });
    await within(events).findByText("Gust");
    const options = within(within(events).getByRole("combobox", { name: "Reading" })).getAllByRole("option").map(item => item.textContent);
    expect(options).toContain("Wind · Building broker");
    expect(options).toContain("Air temperature · Room station");
    const gust = [...events.querySelectorAll(".rp-row")].find(row => row.querySelector(".rp-type > a")?.textContent === "Gust")!;
    expect(gust.querySelector(".rp-source-link")?.textContent).toBe("Building broker");
    expect(gust.querySelector(".rp-context")?.textContent).toBe("2 signals · joint result");
    expect(gust.querySelector(".rp-reading-links")?.textContent).toBe("WindRain");
    expect(within(gust as HTMLElement).getByRole('link', { name: 'Wind' }).getAttribute('href'))
      .toBe('/details/broker/broker?event=gust&signal=wind');
    fireEvent.click(within(gust as HTMLElement).getByRole('link', { name: 'Building broker' }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/details/broker/broker"));
    expect(router.state.location.search).toBe('?event=gust');
  });

  it("keeps row actions in a menu and asks in the application dialog before deleting", async () => {
    withReports();
    vi.mocked(apiUtils.delete).mockResolvedValue(undefined);
    mount("/anomalies");
    await screen.findByText("Temperature spike");
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    const [menu] = screen.getAllByRole("button", { name: /^Actions for Room station at / });
    fireEvent.keyDown(menu!, { key: "Enter" });
    expect(screen.getAllByRole("menuitem").map(item => item.textContent)).toEqual(["Copy anomaly link", "Filter to Room station", "Delete anomaly"]);
    fireEvent.click(screen.getByRole("menuitem", { name: "Delete anomaly" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete this anomaly?" });
    expect(apiUtils.post).toHaveBeenCalledWith('/v1/alarms/deletion-preview', { alarm_ids: ['new'] });
    expect(apiUtils.delete).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete anomaly" }));
    await waitFor(() => expect(apiUtils.post).toHaveBeenCalledWith('/v1/alarms/delete', { token: 'reviewed' }));
  });

  it("filters Reporting with its own Source filter while keeping range and p-value, and opens the Source page from the Catalogue", async () => {
    const items = reports();
    withReports(items);
    const starred = favouritesServer();
    const { router } = mount("/anomalies?range=7d&p=0.01");
    const events = await screen.findByRole("region", { name: "Anomaly events" });
    await within(events).findByText("Temperature spike");
    const index = buildNavigationIndex(fixture());
    const stationKey = index.objectKeys.get("station")![0]!;
    fireEvent.change(within(events).getByRole("combobox", { name: "Source" }), { target: { value: stationKey } });
    await waitFor(() => {
      const search = new URLSearchParams(router.state.location.search);
      expect(search.get("scope")).toBe(stationKey);
      expect(search.get("range")).toBe("7d");
      expect(search.get("p")).toBe("0.01");
    });
    // Clicking a Catalogue item from Reporting always opens the canonical Source page.
    await enterReadings();
    fireEvent.click(screen.getByRole("button", { name: "Room station, open" }));
    const preview = await screen.findByRole("region", { name: "Device preview" });
    expect(router.state.location.pathname).toBe("/sources");
    // Devices can be pinned directly from the Source page header.
    fireEvent.click(within(preview).getByRole("button", { name: "Pin device" }));
    await waitFor(() => expect(starred).toContainEqual({ kind: "device", id: "station" }));
    // Anomalies tab on the Source page shows its anomalies and links cleanly to Reporting.
    fireEvent.click(screen.getByRole("tab", { name: "Anomalies" }));
    const panel = await screen.findByRole("region", { name: "Source anomalies" });
    expect(await within(panel).findByText("Temperature spike")).toBeTruthy();
    expect(within(panel).getByRole("link", { name: "Open in Reporting" }).getAttribute("href"))
      .toBe(`/anomalies?scope=${encodeURIComponent(stationKey)}`);
  });
});
