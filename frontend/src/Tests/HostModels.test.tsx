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
});
