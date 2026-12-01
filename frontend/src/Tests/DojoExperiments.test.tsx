import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DojoWorkspace } from "@/features/dojo/DojoWorkspace";
import { dojoApi } from "@/features/dojo/api";
import { experimentProgress, formatDelta, formatSpread } from "@/features/dojo/experiments";
import type { ExperimentSummary, ExperimentTable, ExperimentView } from "@/types/dojo.generated";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ userId: 1, isAuthenticated: true, isGuest: false,
  can: (permission: string) => permission === "use_dojo" }) }));
vi.mock("@/components/theme-provider", () => ({ useTheme: () => ({ resolvedTheme: "light", setTheme: vi.fn() }) }));
vi.mock("@/features/workspace/catalogue-context", () => ({
  useCatalogue: () => ({ selected: undefined, streamIds: [], selectSource: vi.fn(), document: { readings: [] } }),
}));
vi.mock("@/features/workspace/SelectedSourceBar", () => ({ SelectedSourceBar: () => null }));
vi.mock("@/features/dojo/api", () => ({ dojoApi: {
  datasets: vi.fn(), suites: vi.fn(), experiments: vi.fn(), experiment: vi.fn(), experimentTable: vi.fn(),
  experimentCsv: vi.fn(), cancelExperiment: vi.fn(), deleteExperiment: vi.fn(),
} }));

const T0 = "2024-01-01T00:00:00Z";
const ARMS = ["forest · settings.seed=1", "forest · settings.seed=2"];
const summary: ExperimentSummary = { id: "e1", name: "Windows", description: "", arms: 2, suites: 1, studies: 4,
  runs: { succeeded: 3, running: 1 }, complete: false, created_by: null, created_by_agent: "Night", created_at: T0 };
const view: ExperimentView = { ...summary, arm_list: ARMS.map(name => ({ name, design: "forest", settings: {} })),
  suite_ids: ["s1"], grid: { "settings.window": [5, 10], "settings.seed": [1, 2] }, repeat_over: ["settings.seed"], cells: [] };
const cell = (arm: string, suiteId: string, mean: number) =>
  ({ arm, suite_id: suiteId, value: { mean, sd: 0.02, repeats: 2 }, pending: 0 });
const table = (baseline: string): ExperimentTable => ({
  experiment_id: "e1", metric: "scores.vus_pr", baseline, arms: ARMS, suites: [{ id: "s1", name: "Pumps" }],
  cells: [cell(ARMS[0]!, "s1", 0.31), cell(ARMS[1]!, "s1", 0.52)],
  overall: [cell(ARMS[0]!, "", 0.31), cell(ARMS[1]!, "", 0.52)],
  comparisons: [{ arm: ARMS.find(item => item !== baseline)!, compared: 8, higher: 7, lower: 1, ties: 0, mean_delta: 0.21, p_value: 0.02 }],
  complete: true, metrics: ["scores.vus_pr", "alarm_regions.after"],
});

function mount(path: string) {
  const router = createMemoryRouter([{ path: "/dojo", element: <DojoWorkspace /> }], { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(dojoApi.datasets).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(dojoApi.suites).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(dojoApi.experiments).mockResolvedValue({ items: [summary], next_offset: null });
  vi.mocked(dojoApi.experiment).mockResolvedValue(view);
  vi.mocked(dojoApi.experimentTable).mockImplementation(async (_id, query) => table(query.baseline ?? ARMS[0]!));
});
afterEach(cleanup);

describe("Dojo experiments", () => {
  it("lists experiments with their progress and opens one", async () => {
    mount("/dojo?view=experiments");
    const list = await screen.findByRole("table", { name: "Experiments" });
    expect(within(list).getByText("1 run waiting or running · by agent Night")).toBeTruthy();
    expect(within(list).getByRole("link", { name: "Windows" }).getAttribute("href")).toBe("/dojo?experiment=e1");
  });

  it("shows any metric for every arm and suite and compares the arms with a chosen baseline", async () => {
    mount("/dojo?experiment=e1");
    const results = await screen.findByRole("table", { name: "Experiment results" });
    const rows = within(results).getAllByRole("row");
    expect(rows[1]!.textContent).toContain("0.31 ± 0.02");
    expect(screen.getByText(/Repeats over settings.seed/)).toBeTruthy();
    const against = screen.getByRole("table", { name: "Arms against the baseline" });
    expect(within(against).getByText("+0.21")).toBeTruthy();
    expect(within(against).getByText(/unlikely to be chance/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Metric"), { target: { value: "alarm_regions.after" } });
    await waitFor(() => expect(dojoApi.experimentTable).toHaveBeenLastCalledWith("e1",
      { metric: "alarm_regions.after", baseline: undefined }, expect.anything()));
    fireEvent.change(screen.getByLabelText("Baseline"), { target: { value: ARMS[1] } });
    await waitFor(() => expect(dojoApi.experimentTable).toHaveBeenLastCalledWith("e1",
      { metric: "alarm_regions.after", baseline: ARMS[1] }, expect.anything()));
    expect(screen.getByRole("button", { name: "Cancel runs" })).toBeTruthy();
  });

  it("formats a spread, a difference and progress in plain words", () => {
    expect(formatSpread({ mean: 0.41234, sd: 0.0312, repeats: 3 })).toBe("0.412 ± 0.031");
    expect(formatSpread({ mean: 0.5, sd: null, repeats: 1 })).toBe("0.5");
    expect(formatSpread({ mean: null, sd: null, repeats: 0 })).toBe("–");
    expect(formatDelta(-0.0512)).toBe("-0.0512");
    expect(formatDelta(0.2)).toBe("+0.2");
    expect(experimentProgress({ runs: { succeeded: 4 }, complete: true })).toBe("Complete");
    expect(experimentProgress({ runs: { failed: 1, queued: 2 }, complete: false })).toBe("2 runs waiting or running, 1 failed or cancelled");
  });
});
