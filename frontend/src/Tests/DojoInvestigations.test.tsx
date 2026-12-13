import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DojoWorkspace } from "@/features/dojo/DojoWorkspace";
import { dojoApi } from "@/features/dojo/api";
import { caseTally, lateProtocols, latestConclusion } from "@/features/dojo/investigations";
import type { InvestigationEntry, InvestigationSummary, InvestigationView, RunView } from "@/types/dojo.generated";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ userId: 1, isAuthenticated: true, isGuest: false,
  can: (permission: string) => permission === "use_dojo" }) }));
vi.mock("@/components/theme-provider", () => ({ useTheme: () => ({ resolvedTheme: "light", setTheme: vi.fn() }) }));
vi.mock("@/features/charts/EChart", () => ({
  EChart: ({ accessibleDescription }: { accessibleDescription: string }) => <div role="img" aria-label={accessibleDescription} />,
}));
vi.mock("@/features/workspace/catalogue-context", () => ({
  useCatalogue: () => ({ selected: undefined, streamIds: [], selectSource: vi.fn(), document: { readings: [] } }),
}));
vi.mock("@/features/workspace/SelectedSourceBar", () => ({ SelectedSourceBar: () => null }));
vi.mock("@/features/dojo/api", () => ({ dojoApi: {
  datasets: vi.fn(), suites: vi.fn(), experiments: vi.fn(), investigations: vi.fn(), investigation: vi.fn(), addEntry: vi.fn(),
  createInvestigation: vi.fn(), deleteInvestigation: vi.fn(), run: vi.fn(), labels: vi.fn(), points: vi.fn(), results: vi.fn(),
  experimentFront: vi.fn(),
} }));

const T0 = "2024-01-01T00:00:00Z";
const at = (minutes: number) => new Date(Date.parse(T0) + minutes * 60_000).toISOString();
const entry = (position: number, kind: InvestigationEntry["kind"], fields: Partial<InvestigationEntry> = {}): InvestigationEntry => ({
  id: `e${position}`, position, kind, text: `${kind} ${position}`, author: "Scout", by_agent: true, created_at: at(position),
  objectives: [], missing: false, ...fields,
});
const RECORD = [
  entry(1, "evidence", { experiment_id: "ex1", objectives: ["scores.vus_pr:max", "false_alarms_per_day:min"] }),
  entry(2, "protocol"),
  entry(3, "case", { run_id: "r1", dataset_id: "d1", start_at: at(50), end_at: at(60), reading: "supports" }),
  entry(4, "case", { run_id: "r1", dataset_id: "d1", start_at: at(70), end_at: at(80), reading: "contradicts" }),
  entry(5, "conclusion", { text: "Learning from alarms hides faults; keep it off." }),
];
const summary: InvestigationSummary = { id: "in1", question: "Does a monitor learn a fault as normal?", status: "concluded",
  entries: { evidence: 1, protocol: 1, case: 2, conclusion: 1 }, created_by: null, created_by_agent: "Scout", created_at: T0, updated_at: at(5) };
const view: InvestigationView = { ...summary, context: "Seen on pump 3", record: RECORD };
const run = { id: "r1", dataset_id: "d1", name: "Learning on", bindings: [{ slot_id: "value", series_id: "s1", series_name: "Power" }] } as RunView;

function mount(path: string) {
  const router = createMemoryRouter([{ path: "/dojo", element: <DojoWorkspace /> }], { initialEntries: [path] });
  render(<RouterProvider router={router} />);
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(dojoApi.datasets).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(dojoApi.suites).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(dojoApi.experiments).mockResolvedValue({ items: [], next_offset: null });
  vi.mocked(dojoApi.investigations).mockResolvedValue({ items: [summary], next_offset: null });
  vi.mocked(dojoApi.investigation).mockResolvedValue(view);
  vi.mocked(dojoApi.run).mockResolvedValue(run);
  vi.mocked(dojoApi.labels).mockResolvedValue({ items: [] });
  vi.mocked(dojoApi.points).mockResolvedValue({ items: [{ timestamp: at(55), value: 3 }], next_after: null });
  vi.mocked(dojoApi.results).mockResolvedValue({ items: [], next_after: null });
  vi.mocked(dojoApi.experimentFront).mockResolvedValue({ experiment_id: "ex1", constraints: [], points: [], front: [], complete: true,
    metrics: [], objectives: [{ metric: "scores.vus_pr", direction: "max" }, { metric: "false_alarms_per_day", direction: "min" }] });
});
afterEach(cleanup);

describe("Dojo investigations", () => {
  it("lists investigations with their status and opens one", async () => {
    mount("/dojo?view=investigations");
    const list = await screen.findByRole("table", { name: "Investigations" });
    expect(within(list).getByText("Waiting for review")).toBeTruthy();
    expect(within(list).getByRole("link", { name: summary.question }).getAttribute("href")).toBe("/dojo?investigation=in1");
  });

  it("shows the conclusion, how the cases lean and the record in order, and takes a review", async () => {
    mount("/dojo?investigation=in1");
    const conclusion = await screen.findByRole("region", { name: "Latest conclusion" });
    expect(within(conclusion).getByText("Learning from alarms hides faults; keep it off.")).toBeTruthy();
    expect(screen.getByRole("img", { name: "1 supports the answer, 1 contradicts the answer" })).toBeTruthy();
    const record = screen.getByRole("region", { name: "Record" });
    // Evidence entries add lists of their own once their runs load; only the record's own items count.
    const entries = within(record).getAllByRole("listitem").filter(item => !item.parentElement?.closest("li"));
    expect(entries.map(item => item.id)).toEqual(["entry-1", "entry-2", "entry-3", "entry-4", "entry-5"]);
    // The protocol came after the evidence it should have planned.
    expect(within(record).getByText(/Written after the first evidence/)).toBeTruthy();
    expect(await within(record).findAllByRole("img", { name: /around the case window/ })).toHaveLength(2);
    expect(dojoApi.experimentFront).toHaveBeenCalledWith("ex1", ["scores.vus_pr:max", "false_alarms_per_day:min"], [], expect.anything());
    vi.mocked(dojoApi.addEntry).mockResolvedValue({ ...view, status: "questioned" });
    fireEvent.click(screen.getByLabelText("Question"));
    fireEvent.change(screen.getByLabelText("Why"), { target: { value: "Show a second pump" } });
    fireEvent.click(screen.getByRole("button", { name: "Add review" }));
    await waitFor(() => expect(dojoApi.addEntry).toHaveBeenCalledWith("in1",
      { kind: "review", text: "Show a second pump", verdict: "question" }));
    expect(await screen.findByText("Questioned")).toBeTruthy();
  });

  it("reads a record's cases, late protocols and latest conclusion", () => {
    expect(caseTally(RECORD)).toEqual({ supports: 1, contradicts: 1, unclear: 0 });
    expect([...lateProtocols(RECORD)]).toEqual(["e2"]);
    expect(lateProtocols([entry(1, "protocol"), entry(2, "evidence", { run_id: "r1" })]).size).toBe(0);
    expect(latestConclusion([...RECORD, entry(6, "review"), entry(7, "conclusion")])?.id).toBe("e7");
  });
});
