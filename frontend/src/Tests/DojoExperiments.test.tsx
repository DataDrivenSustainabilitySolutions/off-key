import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DojoWorkspace } from "@/features/dojo/DojoWorkspace";
import { dojoApi } from "@/features/dojo/api";
import { experimentProgress, formatDelta, formatSpread, frontChartOption, frontQuery } from "@/features/dojo/experiments";
import type { ExperimentFront, ExperimentSummary, ExperimentTable, ExperimentView } from "@/types/dojo.generated";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ userId: 1, isAuthenticated: true, isGuest: false,
  can: (permission: string) => permission === "use_dojo" }) }));
vi.mock("@/components/theme-provider", () => ({ useTheme: () => ({ resolvedTheme: "light", setTheme: vi.fn() }) }));
vi.mock("@/features/workspace/catalogue-context", () => ({
  useCatalogue: () => ({ selected: undefined, streamIds: [], selectSource: vi.fn(), document: { readings: [] } }),
}));
vi.mock("@/features/charts/EChart", () => ({
  EChart: ({ accessibleDescription }: { accessibleDescription: string }) => <div role="img" aria-label={accessibleDescription} />,
}));
vi.mock("@/features/workspace/SelectedSourceBar", () => ({ SelectedSourceBar: () => null }));
vi.mock("@/features/dojo/api", () => ({ dojoApi: {
  datasets: vi.fn(), suites: vi.fn(), experiments: vi.fn(), investigations: vi.fn(), experiment: vi.fn(), experimentTable: vi.fn(), experimentFront: vi.fn(),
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

const spread = (mean: number) => ({ mean, sd: 0.01, repeats: 2 });
const FRONT: ExperimentFront = {
  experiment_id: "e1", complete: true, metrics: ["scores.vus_pr", "false_alarms_per_day", "cost.replay_seconds"],
  objectives: [{ metric: "scores.vus_pr", direction: "max" }, { metric: "false_alarms_per_day", direction: "min" }],
  constraints: [{ metric: "cost.replay_seconds", bound: "<=", value: 60 }],
  front: [ARMS[1]!],
  points: [
    { arm: ARMS[0]!, values: [spread(0.31), spread(4)], constraint_values: [spread(20)], feasible: true, violations: [],
      rank: 2, dominated_by: [ARMS[1]!] },
    { arm: ARMS[1]!, values: [spread(0.52), spread(2)], constraint_values: [spread(30)], feasible: true, violations: [],
      rank: 1, dominated_by: [] },
    { arm: "slow", values: [spread(0.6), spread(1)], constraint_values: [spread(90)], feasible: false,
      violations: ["cost.replay_seconds<=60"], rank: null, dominated_by: [] },
  ],
};
const COLORS = { primary: "#1", mutedForeground: "#2", border: "#3", foreground: "#4" } as unknown as Parameters<typeof frontChartOption>[3];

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
  vi.mocked(dojoApi.investigations).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(dojoApi.experiment).mockResolvedValue(view);
  vi.mocked(dojoApi.experimentTable).mockImplementation(async (_id, query) => table(query.baseline ?? ARMS[0]!));
  vi.mocked(dojoApi.experimentFront).mockImplementation(async (_id, objectives) => ({ ...FRONT,
    objectives: objectives.map(item => { const [metric, direction] = item.split(":"); return { metric: metric!, direction: direction as "max" | "min" }; }) }));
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

  it("draws the trade-offs between objectives and says why an arm is not on the front", async () => {
    mount("/dojo?experiment=e1");
    expect(await screen.findByRole("img", { name: `3 arms by scores.vus_pr and false_alarms_per_day; 1 on the front` })).toBeTruthy();
    expect(dojoApi.experimentFront).toHaveBeenCalledWith("e1", ["scores.vus_pr:max", "false_alarms_per_day:min"], [], expect.anything());
    const arms = screen.getByRole("table", { name: "Arms by front" });
    const rows = within(arms).getAllByRole("row");
    expect(rows[1]!.textContent).toContain(ARMS[1]);
    expect(within(arms).getByText(`Beaten by ${ARMS[1]}`)).toBeTruthy();
    expect(within(arms).getByText("Breaks cost.replay_seconds<=60")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Add constraint" }));
    fireEvent.change(screen.getByLabelText("Value of constraint 1"), { target: { value: "3" } });
    await waitFor(() => expect(dojoApi.experimentFront).toHaveBeenLastCalledWith("e1",
      ["scores.vus_pr:max", "false_alarms_per_day:min"], ["false_alarms_per_day<=3"], expect.anything()));
    fireEvent.change(screen.getByLabelText("Direction of objective 2"), { target: { value: "max" } });
    await waitFor(() => expect(dojoApi.experimentFront).toHaveBeenLastCalledWith("e1",
      ["scores.vus_pr:max", "false_alarms_per_day:max"], ["false_alarms_per_day<=3"], expect.anything()));
  });

  it("builds the front query and puts each arm in its group on the chart", () => {
    expect(frontQuery([{ metric: "a", direction: "max" }, { metric: "b", direction: "min" }],
      [{ metric: "c", bound: ">=", value: "0.5" }, { metric: "d", bound: "<=", value: "" }, { metric: "e", bound: "<=", value: "x" }]))
      .toEqual({ objectives: ["a:max", "b:min"], constraints: ["c>=0.5"] });
    const option = frontChartOption(FRONT, 0, 1, COLORS) as unknown as {
      series: Array<{ name: string; data: Array<{ name: string; value: number[] }> }>; xAxis: { name: string } };
    expect(option.xAxis.name).toBe("scores.vus_pr (higher is better)");
    expect(option.series.map(item => [item.name, item.data.map(point => point.name)])).toEqual([
      ["On the front", [ARMS[1]]], ["Behind the front", [ARMS[0]]], ["Breaks a constraint", ["slow"]]]);
    expect(option.series[0]!.data[0]!.value).toEqual([0.52, 2]);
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
