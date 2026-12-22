import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ComponentGraphMonitorCreate,
  ComponentGraphMonitorStarted,
  HostModelsView,
  HostModelStatus,
} from "@/types/api.generated";
import { CardView } from "../features/composer/CardView";
import { libraryOf, type Graph, type LibraryEntry } from "../features/composer/graph";
import { StartMonitorPanel } from "../features/composer/StartMonitorPanel";

const listHostModels = vi.fn<() => Promise<HostModelsView>>();
const downloadHostModel = vi.fn<(model: string) => Promise<HostModelStatus>>();
const startMonitor = vi.fn<(payload: ComponentGraphMonitorCreate) => Promise<ComponentGraphMonitorStarted>>();
const getSystem = vi.fn();

vi.mock("@/domain/system/systemApi", () => ({
  systemApi: {
    get: (...args: unknown[]) => getSystem(...args),
  },
}));

vi.mock("../features/composer/api", async importOriginal => {
  const actual = await importOriginal<typeof import("../features/composer/api")>();
  return {
    ...actual,
    composerApi: {
      ...actual.composerApi,
      listHostModels: (...args: unknown[]) => listHostModels(...(args as [])),
      downloadHostModel: (model: string) => downloadHostModel(model),
      startMonitor: (payload: ComponentGraphMonitorCreate) => startMonitor(payload),
    },
  };
});

const TIMESTRAL_ENTRY: LibraryEntry = {
  component: "timestral-forecaster@0.1.0",
  digest: "sha256:88e9a2f5794bf2a6d3ac0d9352197a73d3cd07d83df926c3679fe234aa576ab1",
  builtIn: true,
  runtime: "remote-forecast",
  author: { kind: "member", name: "Aberration model service" },
  source: {
    path: "components/host/src/builtin_remote.rs",
    text: "// Host-backed component executed through the forecast model service.",
  },
  card: {
    title: "Timestral forecaster",
    description: "Pretrained quantile forecaster served by the forecast sidecar.",
    role: "model",
    category: "pretrained-forecaster",
    version: "0.1.0",
    learns: false,
    inputs: [{ name: "x", type: "features", shape: "per-feature", description: "Reading to forecast." }],
    outputs: [
      { name: "score", type: "score", shape: "per-feature", description: "Miss score." },
      { name: "residual", type: "features", shape: "per-feature", description: "Signed forecast error." },
      { name: "expected", type: "features", shape: "per-feature", description: "Forecast median." },
    ],
    settings: [],
  },
};

const TIMESTRAL_GRAPH: Graph = {
  format: "aberration.graph/1",
  title: "Timestral watch",
  inputs: [{ id: "temp", reading: { source: "oven", entity: "z1", field: "temp" } }],
  nodes: [{
    id: "fc",
    component: TIMESTRAL_ENTRY.component,
    digest: TIMESTRAL_ENTRY.digest,
    settings: { model: "mistralai/Timestral-5M", context: 128, horizon: 16, stride: 16, interval: "90%" },
  }],
  wires: [{ from: "temp", to: "fc.x" }],
};

describe("Host-backed model components in Composer", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getSystem.mockResolvedValue({
      revision: 1,
      can_edit: true,
      storage_origin: "saved",
      document: {
        schema_version: 1,
        format: "aberration-system",
        label: "Oven",
        default_policy: { mode: "off", interval_seconds: 1 },
        brokers: [],
        devices: [],
        groups: [],
        readings: [{ id: "r-temp", label: "Zone 1", broker_id: "b1", topic: "oven/z1", value_type: "number", category: "temp" }],
      },
      runtime: { mode: "collection", message: "ok", bindings: { "r-temp": { policy: { mode: "original", interval_seconds: 1 } } } },
    });
  });

  it("shows forecast model service status and lets members trigger weight downloads", async () => {
    listHostModels.mockResolvedValue({
      configured: true,
      available: true,
      error: null,
      components: [],
      models: [
        {
          id: "seasonal-naive",
          family: "baseline",
          label: "Seasonal naive",
          task: "forecast",
          device: "cpu",
          multivariate: false,
          parameters: null,
          download_bytes: 0,
          status: "ready",
          progress: null,
          error: null,
        },
        {
          id: "mistralai/Timestral-5M",
          family: "timestral",
          label: "Timestral 5M",
          task: "forecast",
          device: "cpu",
          multivariate: false,
          parameters: 5_000_000,
          download_bytes: 21_000_000,
          status: "not_downloaded",
          progress: null,
          error: null,
        },
      ],
    });
    downloadHostModel.mockResolvedValue({
      id: "mistralai/Timestral-5M",
      family: "timestral",
      label: "Timestral 5M",
      task: "forecast",
      device: "cpu",
      multivariate: false,
      parameters: 5_000_000,
      download_bytes: 21_000_000,
      status: "downloading",
      progress: 0.1,
      error: null,
    });

    render(<CardView entry={TIMESTRAL_ENTRY} canCurate />);

    expect(screen.getByText("Model service")).toBeTruthy();
    expect(screen.getByText("Forecast sidecar (server-side)")).toBeTruthy();
    expect(screen.queryByText(/Export \.rs/)).toBeNull();

    const status = await screen.findByRole("region", { name: "Model service status" });
    await waitFor(() => {
      expect(within(status).getByText("Ready")).toBeTruthy();
    });

    const downloadBtn = within(status).getByRole("button", { name: /Download/ });
    fireEvent.click(downloadBtn);

    await waitFor(() => {
      expect(downloadHostModel).toHaveBeenCalledWith("mistralai/Timestral-5M");
      expect(within(status).getByText("Downloading (10%)")).toBeTruthy();
    });
  });

  it("explains clearly when FORECAST_API_URL is not configured", async () => {
    listHostModels.mockResolvedValue({
      configured: false,
      available: false,
      error: "FORECAST_API_URL is not configured on this server.",
      components: [],
      models: [],
    });

    render(<CardView entry={TIMESTRAL_ENTRY} canCurate />);

    await waitFor(() => {
      expect(screen.getByText(/Not configured on this server/)).toBeTruthy();
    });
  });

  it("shows model weight readiness in StartMonitorPanel and surfaces pending_models after start", async () => {
    listHostModels.mockResolvedValue({
      configured: true,
      available: true,
      error: null,
      components: [],
      models: [{
        id: "mistralai/Timestral-5M",
        family: "timestral",
        label: "Timestral 5M",
        task: "forecast",
        device: "cpu",
        multivariate: false,
        parameters: 5_000_000,
        download_bytes: 21_000_000,
        status: "not_downloaded",
        progress: null,
        error: null,
      }],
    });
    downloadHostModel.mockResolvedValue({
      id: "mistralai/Timestral-5M",
      family: "timestral",
      label: "Timestral 5M",
      task: "forecast",
      device: "cpu",
      multivariate: false,
      parameters: 5_000_000,
      download_bytes: 21_000_000,
      status: "downloading",
      progress: 0.25,
      error: null,
    });
    startMonitor.mockResolvedValue({
      monitor_id: "mon-1",
      display_name: "Timestral watch",
      reading_ids: ["r-temp"],
      shadow: true,
      stage: "starting",
      pending_models: ["mistralai/Timestral-5M"],
    });

    render(
      <MemoryRouter>
        <StartMonitorPanel
          graph={TIMESTRAL_GRAPH}
          library={libraryOf([TIMESTRAL_ENTRY])}
          disabled={false}
          initialBindings={{ temp: ["r-temp"] }}
          onClose={() => undefined}
        />
      </MemoryRouter>,
    );

    const weights = await screen.findByRole("region", { name: "Model weights" });
    expect(within(weights).getByText(/Not downloaded yet/)).toBeTruthy();

    fireEvent.click(within(weights).getByRole("button", { name: "Download now" }));
    await waitFor(() => {
      expect(downloadHostModel).toHaveBeenCalledWith("mistralai/Timestral-5M");
      expect(within(weights).getByText(/Downloading \(25%\)/)).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: "Start shadow monitor" }));
    await waitFor(() => {
      expect(startMonitor).toHaveBeenCalledTimes(1);
      expect(screen.getByText(/Downloading weights for mistralai\/Timestral-5M/)).toBeTruthy();
    });
  });

  it("filters window-scorer CardView to score_window models and shows device + multivariate badges", async () => {
    const windowScorerEntry: LibraryEntry = {
      component: "window-scorer@0.1.0",
      digest: "sha256:1111111111111111111111111111111111111111111111111111111111111111",
      builtIn: true,
      runtime: "remote-inference",
      author: { kind: "member", name: "Aberration model service" },
      source: {
        path: "components/host/src/builtin_remote.rs",
        text: "// Host-backed component executed through the model inference service.",
      },
      card: {
        title: "Multivariate window scorer",
        description: "Host-backed multivariate anomaly scorer.",
        role: "model",
        category: "window-scorer",
        version: "0.1.0",
        learns: false,
        inputs: [{ name: "x", type: "features", shape: "joint", description: "Multivariate window." }],
        outputs: [{ name: "score", type: "score", shape: "joint", description: "Anomaly score." }],
        settings: [{
          name: "model",
          description: "Model ID",
          kind: {
            choice: {
              options: ["multivariate/pca-reconstruction", "multivariate/mahalanobis-distance"],
              default: "multivariate/pca-reconstruction",
            },
          },
        }],
      },
    };
    listHostModels.mockResolvedValue({
      configured: true,
      available: true,
      error: null,
      components: [],
      models: [
        {
          id: "mistralai/Timestral-5M",
          family: "timestral",
          label: "Timestral 5M",
          task: "forecast",
          device: "cpu",
          multivariate: false,
          parameters: 5_000_000,
          download_bytes: 21_000_000,
          status: "ready",
          progress: null,
          error: null,
        },
        {
          id: "multivariate/pca-reconstruction",
          family: "multivariate",
          label: "PCA Reconstruction",
          task: "score_window",
          device: "cpu",
          multivariate: true,
          parameters: null,
          download_bytes: 0,
          status: "ready",
          progress: null,
          error: null,
        },
        {
          id: "gpu/outformer-base",
          family: "outformer",
          label: "Outformer",
          task: "score_window",
          device: "cuda",
          multivariate: true,
          parameters: 12_000_000,
          download_bytes: 48_000_000,
          status: "ready",
          progress: null,
          error: null,
        },
      ],
    });

    render(<CardView entry={windowScorerEntry} canCurate />);

    expect(screen.getByText("Model inference sidecar (server-side)")).toBeTruthy();
    const status = await screen.findByRole("region", { name: "Model service status" });
    await waitFor(() => {
      expect(within(status).getByText("multivariate/pca-reconstruction")).toBeTruthy();
      expect(within(status).getByText("gpu/outformer-base")).toBeTruthy();
    });
    expect(within(status).queryByText("mistralai/Timestral-5M")).toBeNull();
    expect(within(status).getByText("CPU")).toBeTruthy();
    expect(within(status).getByText("GPU")).toBeTruthy();
    expect(within(status).getAllByText("Multivariate")).toHaveLength(2);
  });

  it("posts composerApi.replayGraph to /v1/components/replay-graph", async () => {
    const apiClient = await import("@/lib/api-client");
    const postSpy = vi.spyOn(apiClient.apiUtils, "post").mockResolvedValue({
      ticks: 10,
      passed: true,
      failure: null,
      fired_count: 0,
      fired_per_day: 0,
      fired: [],
      dataset_id: null,
      start: "2026-01-01T00:00:00Z",
      end: "2026-01-01T00:00:10Z",
      seconds: 0.05,
      label_evaluation: null,
      recording: null,
    });
    const { composerApi } = await import("../features/composer/api");

    await composerApi.replayGraph({
      graph: TIMESTRAL_GRAPH as unknown as Record<string, unknown>,
      readings_csv: "time,temp\n1000,20.0\n",
      include_recording: true,
    });

    expect(postSpy).toHaveBeenCalledWith(
      "/v1/components/replay-graph",
      expect.objectContaining({ include_recording: true }),
      undefined,
    );
    postSpy.mockRestore();
  });

  it("extracts and renders sorted per-sensor multivariate attributions", async () => {
    const { SensorAttributions } = await import(
      "../components/SensorAttributions"
    );
    const { extractSensorAttributions } = await import(
      "../lib/attributions"
    );
    const items = extractSensorAttributions(
      [{
        detector_id: "ws",
        score: 12.0,
        surprise: null,
        attributions: [
          { target: "r-temp", score: 2.4, share: 0.2 },
          { target: "r-press", score: 9.6, share: 0.8 },
        ],
      }],
      id => (id === "r-press" ? "Chamber pressure" : id === "r-temp" ? "Zone 1" : id),
    );
    expect(items.map(item => [item.label, item.percent])).toEqual([
      ["Chamber pressure", 80],
      ["Zone 1", 20],
    ]);

    render(<SensorAttributions items={items} heading="Estimated sensor contributions" />);
    const region = screen.getByRole("region", { name: "Estimated sensor contributions" });
    expect(within(region).getByText("Chamber pressure")).toBeTruthy();
    expect(within(region).getByText("80%")).toBeTruthy();
    expect(within(region).getByText("Zone 1")).toBeTruthy();
    expect(within(region).getByText("20%")).toBeTruthy();
  });

  it("builds valid host-model starter templates from the live library", async () => {
    const { composerTemplates } = await import("../features/composer/templates");
    const { BUILT_IN_ENTRIES } = await import("../features/composer/graphMeta");
    const { graphIssues } = await import("../features/composer/graph");

    const windowScorerEntry: LibraryEntry = {
      component: "window-scorer@0.1.0",
      digest: "sha256:2222222222222222222222222222222222222222222222222222222222222222",
      builtIn: true,
      runtime: "remote-inference",
      author: { kind: "member", name: "Aberration model service" },
      source: { path: "components/host/src/builtin_remote.rs", text: "" },
      card: {
        title: "Multivariate window scorer",
        description: "Multivariate scorer",
        role: "model",
        category: "window-scorer",
        version: "0.1.0",
        learns: false,
        inputs: [{ name: "x", type: "features", shape: "joint", description: "Window" }],
        outputs: [{ name: "score", type: "score", shape: "joint", description: "Score" }],
        settings: [
          {
            name: "model",
            description: "Model",
            kind: {
              choice: {
                options: ["multivariate/pca-reconstruction", "multivariate/mahalanobis-distance"],
                default: "multivariate/pca-reconstruction",
              },
            },
          },
          { name: "context", description: "Context", kind: { integer: { min: 16, max: 2048, default: 64 } } },
          { name: "stride", description: "Stride", kind: { integer: { min: 1, max: 64, default: 1 } } },
        ],
      },
    };
    const lib = libraryOf([...BUILT_IN_ENTRIES, TIMESTRAL_ENTRY, windowScorerEntry]);
    const templates = composerTemplates(lib);
    expect(templates.map(t => t.id)).toEqual([
      "timestral-forecast",
      "multivariate-window-scorer",
    ]);

    for (const template of templates) {
      const built = template.build();
      // Only unnamed input readings are expected until bound by the member.
      const nonNamingIssues = graphIssues(built, lib).filter(
        issue => !issue.message.includes("Name the source"),
      );
      expect(nonNamingIssues).toEqual([]);
    }
  });

  it("extracts replay attributions, finds the peak tick, and renders them in ReplayScrubber and NodePanel", async () => {
    const { parseRecording, peakAttributedTick, tickAttributions } = await import(
      "../features/composer/recording"
    );
    const { ReplayScrubber } = await import("../features/composer/ReplayScrubber");
    const { NodePanel } = await import("../features/composer/NodePanel");
    const { GRAPH_FORMAT } = await import("../features/composer/graph");

    const windowScorerEntry: LibraryEntry = {
      component: "window-scorer@0.1.0",
      digest: "sha256:2222222222222222222222222222222222222222222222222222222222222222",
      builtIn: true,
      runtime: "remote-inference",
      author: { kind: "member", name: "Aberration model service" },
      source: { path: "components/host/src/builtin_remote.rs", text: "" },
      card: {
        title: "Multivariate window scorer",
        description: "Multivariate scorer",
        role: "model",
        category: "window-scorer",
        version: "0.1.0",
        learns: false,
        inputs: [{ name: "x", type: "features", shape: "joint", description: "Window" }],
        outputs: [{ name: "score", type: "score", shape: "joint", description: "Score" }],
        settings: [],
      },
    };
    const graph: Graph = {
      format: GRAPH_FORMAT,
      title: "Multivariate replay",
      inputs: [
        {
          id: "sensors",
          readings: [
            { source: "plant", entity: "oven", field: "temp" },
            { source: "plant", entity: "oven", field: "pressure" },
          ],
        },
      ],
      nodes: [
        {
          id: "scorer",
          component: windowScorerEntry.component,
          digest: windowScorerEntry.digest,
          settings: {},
        },
      ],
      wires: [{ from: "sensors", to: "scorer.x" }],
    };
    const ndjson = [
      JSON.stringify({
        format: "aberration.recording/1",
        graph: "sha256:test",
        host: "0.1.0",
        from: 1_700_000_000_000,
        to: 1_700_000_002_000,
        ticks: 3,
        every: 0,
      }),
      JSON.stringify({ time: 1_700_000_000_000, ports: { sensors: [10, 20], "scorer.score": null } }),
      JSON.stringify({
        time: 1_700_000_001_000,
        ports: { sensors: [10, 35], "scorer.score": 10.0 },
        attributions: [{ node: "scorer", score: 10.0, feature_scores: [2.0, 8.0] }],
      }),
      JSON.stringify({
        time: 1_700_000_002_000,
        ports: { sensors: [10, 21], "scorer.score": 1.0 },
        attributions: [{ node: "scorer", score: 1.0, feature_scores: [0.5, 0.5] }],
      }),
    ].join("\n");

    const recording = parseRecording(ndjson);
    expect(peakAttributedTick(recording)).toBe(1);
    const items = tickAttributions(recording.ticks[1], graph);
    expect(items.map(item => [item.label, item.percent])).toEqual([
      ["oven · pressure", 80],
      ["oven · temp", 20],
    ]);

    render(
      <>
        <ReplayScrubber
          recording={recording}
          tick={1}
          events={[]}
          onTick={() => {}}
          attributions={items}
        />
        <NodePanel
          graph={graph}
          library={libraryOf([windowScorerEntry])}
          issues={[]}
          selected="scorer"
          values={recording.ticks[1]?.ports}
          attributions={items}
          onChange={() => {}}
          onRemove={() => {}}
        />
      </>,
    );
    const scrubberRegion = screen.getByRole("region", { name: "Sensor contributions at this tick" });
    expect(within(scrubberRegion).getByText("oven · pressure")).toBeTruthy();
    expect(within(scrubberRegion).getByText("80%")).toBeTruthy();

    const stepRegion = screen.getByRole("region", { name: "Step sensor contributions" });
    expect(within(stepRegion).getByText("oven · temp")).toBeTruthy();
    expect(within(stepRegion).getByText("20%")).toBeTruthy();
  });
});
