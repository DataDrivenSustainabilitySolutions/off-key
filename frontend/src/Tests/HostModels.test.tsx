import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { HostModelsView, HostModelStatus } from "@/types/api.generated";
import { CardView } from "../features/composer/CardView";
import type { LibraryEntry } from "../features/composer/graph";

const listHostModels = vi.fn<() => Promise<HostModelsView>>();
const downloadHostModel = vi.fn<(model: string) => Promise<HostModelStatus>>();

vi.mock("../features/composer/api", async importOriginal => {
  const actual = await importOriginal<typeof import("../features/composer/api")>();
  return {
    ...actual,
    composerApi: {
      ...actual.composerApi,
      listHostModels: (...args: unknown[]) => listHostModels(...(args as [])),
      downloadHostModel: (model: string) => downloadHostModel(model),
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
    inputs: [{ name: "x", type: "value", shape: "per-feature", description: "Reading to forecast." }],
    outputs: [{ name: "score", type: "score", shape: "per-feature", description: "Miss score." }],
    settings: [],
  },
};

describe("Host-backed model components in Composer", () => {
  beforeEach(() => {
    vi.clearAllMocks();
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
});
