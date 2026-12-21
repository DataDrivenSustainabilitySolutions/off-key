import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DojoWorkspace } from "@/features/dojo/DojoWorkspace";
import { dojoApi } from "@/features/dojo/api";
import type { DatasetView, LabelView } from "@/types/dojo.generated";
import { fromLocalInput, toLocalInput } from "@/features/dojo/model";

const access = vi.hoisted(() => ({ allowed: true, monitors: false, guest: false }));
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ userId: 1, isAuthenticated: !access.guest, isGuest: access.guest,
  can: (permission: string) => !access.guest && (
    (access.allowed && permission === "use_dojo") || (access.monitors && permission === "manage_monitors")
  ) }) }));
vi.mock("@/components/theme-provider", () => ({ useTheme: () => ({ resolvedTheme: "light", setTheme: vi.fn() }) }));
vi.mock("@/features/charts/EChart", () => ({
  EChart: ({ accessibleDescription, rangeSelect, onRangeSelect }: { accessibleDescription: string; rangeSelect?: boolean;
    onRangeSelect?: (a: number, b: number) => void }) =>
    <div role="img" aria-label={accessibleDescription}>
      {rangeSelect && onRangeSelect && <button type="button" onClick={() => onRangeSelect(Date.parse("2024-01-01T00:10:00Z"),
        Date.parse("2024-01-01T00:20:00Z"))}>Drag across chart</button>}
    </div>,
}));
vi.mock("@/features/workspace/catalogue-context", () => ({
  useCatalogue: () => ({
    document: {
      brokers: [{ id: "b", label: "Site broker" }],
      devices: [
        { id: "pump-1", label: "Pump 1", kind: "pump", broker_id: "b" },
        { id: "valve-2", label: "Valve 2", kind: "valve", broker_id: "b" },
      ],
      readings: [
        { id: "r1", label: "Voltage", unit: "V", value_type: "number", device_id: "pump-1", broker_id: "b" },
        { id: "r2", label: "Current", unit: "A", value_type: "number", device_id: "pump-1", broker_id: "b" },
        { id: "r3", label: "Mode", value_type: "text", device_id: "pump-1", broker_id: "b" },
        { id: "r4", label: "Position", unit: "%", value_type: "number", device_id: "valve-2", broker_id: "b" },
      ],
      groups: [],
    },
  }),
}));
vi.mock("@/features/composer/GraphComposer", () => ({
  GraphComposer: () => <section aria-label="Graph composer">Graph composer</section>,
}));
vi.mock("@/features/dojo/api", () => ({ dojoApi: {
  datasets: vi.fn(), dataset: vi.fn(), exportDatasetCsv: vi.fn(), importCsv: vi.fn(), importHistory: vi.fn(), changeDataset: vi.fn(), deleteDataset: vi.fn(),
  deleteItems: vi.fn(), points: vi.fn(), labels: vi.fn(), labelSuggestions: vi.fn(), createLabel: vi.fn(), createLabels: vi.fn(), changeLabel: vi.fn(), deleteLabel: vi.fn(),
  pendingLabels: vi.fn(), proposeLabelsByRule: vi.fn(), acceptPendingLabels: vi.fn(), dismissPendingLabels: vi.fn(),
} }));

const T0 = "2024-01-01T00:00:00Z";
const dataset: DatasetView = {
  id: "d1", name: "Pump trips", description: "", origin: "history", point_count: 240, series_count: 2,
  start_at: T0, end_at: "2024-01-01T02:00:00Z", created_by: 1, labels_hidden: false, created_at: T0, source: {},
  series: [
    { id: "s1", position: 0, name: "Voltage", unit: "V", reading_id: "r1", point_count: 120, start_at: T0, end_at: T0 },
    { id: "s2", position: 1, name: "Current", unit: "A", reading_id: "r2", point_count: 120, start_at: T0, end_at: T0 },
  ],
};
const label: LabelView = { id: "l1", dataset_id: "d1", start_at: "2024-01-01T00:30:00Z", end_at: "2024-01-01T00:40:00Z",
  note: "Bearing", created_by: 1, created_at: T0 };

function mount(path: string) {
  const router = createMemoryRouter([{ path: "/designs", element: <DojoWorkspace /> }, { path: "/", element: <p>Monitoring</p> }],
    { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  vi.clearAllMocks();
  access.allowed = true;
  access.monitors = false;
  access.guest = false;
  vi.mocked(dojoApi.datasets).mockResolvedValue({ items: [dataset], next_offset: null });
  vi.mocked(dojoApi.dataset).mockResolvedValue(dataset);
  vi.mocked(dojoApi.labels).mockResolvedValue({ items: [label] });
  vi.mocked(dojoApi.labelSuggestions).mockResolvedValue({ items: [], truncated: false });
  vi.mocked(dojoApi.pendingLabels).mockResolvedValue({ items: [] });
  vi.mocked(dojoApi.points).mockResolvedValue({ items: [{ timestamp: T0, value: 1 }], next_after: null });
});

describe("Designs workspace", () => {
  it("lets public visitors inspect datasets and labels without mutation controls", async () => {
    access.guest = true;
    mount("/designs?dataset=d1");
    expect(await screen.findByRole("heading", { name: "Pump trips" })).toBeTruthy();
    expect((screen.getByRole("button", { name: "Rename dataset" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add label" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete label" })).toBeNull();
    expect(screen.getByText("Bearing")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Delete dataset" })).toBeNull();
  });

  it("names a directly opened dataset and the list on return", async () => {
    mount("/designs?dataset=d1");
    await screen.findByRole("heading", { name: "Pump trips", level: 1 });
    await waitFor(() => expect(document.title).toBe("Pump trips – Designs – Aberration"));
    fireEvent.click(within(screen.getByRole("navigation", { name: "Breadcrumb" })).getByRole("button", { name: "Datasets" }));
    await screen.findByRole("link", { name: "Pump trips" });
    await waitFor(() => expect(document.title).toBe("Datasets – Designs – Aberration"));
  });

  it("names denied dataset links without leaving an unrelated page title", () => {
    access.allowed = false;
    mount("/designs?dataset=d1");
    expect(document.title).toBe("Access denied – Designs – Aberration");
    expect(dojoApi.dataset).not.toHaveBeenCalled();
  });

  it("lets members pick a source directly inside Copy recorded readings without a sidebar selection bar", async () => {
    vi.mocked(dojoApi.importHistory).mockResolvedValue({ ...dataset, id: "d2", name: "Valve 2" });
    const router = mount("/designs?view=datasets");
    expect((await screen.findByRole("link", { name: "Pump trips" })).getAttribute("href")).toBe("/designs?dataset=d1");
    expect(screen.queryByLabelText("Selected source")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copy recorded readings" }));
    const dialog = await screen.findByRole("dialog", { name: "Copy recorded readings" });
    expect(within(dialog).queryByText("Mode")).toBeNull();
    // Switching source in the dialog updates the reading list and default name.
    fireEvent.change(within(dialog).getByRole("combobox", { name: "Source" }), { target: { value: "device:valve-2" } });
    expect(within(dialog).getByRole("checkbox", { name: /Position/ })).toBeTruthy();
    fireEvent.change(within(dialog).getByRole("combobox", { name: "Source" }), { target: { value: "device:pump-1" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Current/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(dojoApi.importHistory).toHaveBeenCalledWith(expect.objectContaining({ name: "Pump 1", reading_ids: ["r1"] })));
    await waitFor(() => expect(router.state.location.search).toBe("?dataset=d2"));
  });

  it("copies everything stored by default and a chosen window on request", async () => {
    vi.mocked(dojoApi.importHistory).mockResolvedValue({ ...dataset, id: "d2", name: "Pump 1" });
    const copy = async (choose: (dialog: HTMLElement) => void) => {
      cleanup();
      const router = mount("/designs?view=datasets");
      fireEvent.click(await screen.findByRole("button", { name: "Copy recorded readings" }));
      const dialog = await screen.findByRole("dialog", { name: "Copy recorded readings" });
      expect((within(dialog).getByRole("radio", { name: "Everything stored" }) as HTMLInputElement).checked).toBe(true);
      choose(dialog);
      const calls = vi.mocked(dojoApi.importHistory).mock.calls.length;
      fireEvent.click(within(dialog).getByRole("button", { name: "Copy" }));
      await waitFor(() => expect(dojoApi.importHistory).toHaveBeenCalledTimes(calls + 1));
      router.dispose();
      return vi.mocked(dojoApi.importHistory).mock.calls[calls]![0];
    };
    const before = Date.now();
    const everything = await copy(dialog => expect(within(dialog).queryByLabelText("From")).toBeNull());
    expect(everything.start).toBeUndefined();
    expect(Date.parse(everything.end)).toBeGreaterThanOrEqual(before);

    const day = await copy(dialog => fireEvent.click(within(dialog).getByRole("radio", { name: "Last 24 hours" })));
    expect(Date.parse(day.end) - Date.parse(day.start!)).toBe(86_400_000 + 1000);

    const custom = await copy(dialog => {
      fireEvent.click(within(dialog).getByRole("radio", { name: "Custom" }));
      fireEvent.change(within(dialog).getByLabelText("From"), { target: { value: "2024-01-01T00:00:00" } });
      fireEvent.change(within(dialog).getByLabelText("To"), { target: { value: "2024-01-02T00:00:00" } });
    });
    expect(custom).toMatchObject({ start: new Date("2024-01-01T00:00:00").toISOString(),
      end: new Date("2024-01-02T00:00:00").toISOString() });
  });

  it("marks a range dragged across the chart as a label", async () => {
    vi.mocked(dojoApi.createLabel).mockResolvedValue({ ...label, id: "l2" });
    mount("/designs?dataset=d1");
    expect((await screen.findByRole("heading", { level: 1 })).textContent).toContain("Pump trips");
    expect(screen.queryByRole("button", { name: "Drag across chart" })).toBeNull();
    const mark = await screen.findByRole("button", { name: "Mark in the chart" });
    fireEvent.click(mark);
    expect(mark.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Drag across chart" }));
    // The drag fills the form and ends the marking.
    expect(screen.getByRole("button", { name: "Mark in the chart" }).getAttribute("aria-pressed")).toBe("false");
    fireEvent.change(screen.getByRole("textbox", { name: /Note/ }), { target: { value: " Seal leak " } });
    fireEvent.click(screen.getByRole("button", { name: "Add label" }));
    await waitFor(() => expect(dojoApi.createLabel).toHaveBeenCalledWith("d1",
      { start_at: "2024-01-01T00:10:00.000Z", end_at: "2024-01-01T00:20:00.000Z", note: "Seal leak" }));
    expect(dojoApi.labels).toHaveBeenCalledTimes(2);
    expect((screen.getByRole("textbox", { name: "Label note" }) as HTMLInputElement).value).toBe("Bearing");
  });

  it("offers recorded alarms that no label covers yet as labels", async () => {
    const suggestion = (start: string, end: string, count: number, monitors = ["m1"]) => ({
      start_at: `2024-01-01T${start}Z`, end_at: `2024-01-01T${end}Z`, alarm_count: count, monitor_ids: monitors, reading_ids: ["r1"] });
    vi.mocked(dojoApi.labelSuggestions).mockResolvedValue({ truncated: false, items: [
      suggestion("00:05:00", "00:09:00", 3, ["m1", "m2"]),
      suggestion("00:35:00", "00:36:00", 2),
      suggestion("01:10:00", "01:10:01", 1),
    ] });
    vi.mocked(dojoApi.createLabels).mockResolvedValue({ items: [] });
    mount("/designs?dataset=d1");
    const list = await screen.findByRole("list", { name: "Suggested labels" });
    expect(dojoApi.labelSuggestions).toHaveBeenCalledWith("d1", {}, expect.any(AbortSignal));
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    within(items[0]!).getByText("3 recorded alarms from 2 monitors");
    screen.getByText("One more overlaps a label already.");

    fireEvent.click(within(items[0]!).getByRole("button", { name: "Adjust" }));
    expect(fromLocalInput((screen.getByLabelText("From") as HTMLInputElement).value)).toBe("2024-01-01T00:05:00.000Z");
    expect(fromLocalInput((screen.getByLabelText("To") as HTMLInputElement).value)).toBe("2024-01-01T00:09:00.000Z");
    expect((screen.getByRole("textbox", { name: /Note/ }) as HTMLInputElement).value).toBe("3 recorded alarms");

    fireEvent.click(within(items[1]!).getByRole("button", { name: "Add as label" }));
    await waitFor(() => expect(dojoApi.createLabels).toHaveBeenCalledWith("d1", { labels: [
      { start_at: "2024-01-01T01:10:00Z", end_at: "2024-01-01T01:10:01Z", note: "Recorded alarm" }] }));
    expect(dojoApi.labels).toHaveBeenCalledTimes(2);

    const addAll = screen.getByRole("button", { name: "Add all as labels" }) as HTMLButtonElement;
    await waitFor(() => expect(addAll.disabled).toBe(false));
    fireEvent.click(addAll);
    // One write for all of them, so a long list stays within the write rate limit.
    await waitFor(() => expect(dojoApi.createLabels).toHaveBeenLastCalledWith("d1", { labels: [
      { start_at: "2024-01-01T00:05:00Z", end_at: "2024-01-01T00:09:00Z", note: "3 recorded alarms" },
      { start_at: "2024-01-01T01:10:00Z", end_at: "2024-01-01T01:10:01Z", note: "Recorded alarm" },
    ] }));
    expect(dojoApi.createLabels).toHaveBeenCalledTimes(2);
    expect(dojoApi.createLabel).not.toHaveBeenCalled();
  });

  it("labels by a rule and lets a member add, adjust or dismiss what members and agents proposed", async () => {
    const proposed = (id: string, start: string, end: string, agent: string | null) => ({
      id, dataset_id: "d1", start_at: `2024-01-01T${start}Z`, end_at: `2024-01-01T${end}Z`, note: agent ? "Hot" : "",
      rule: "Voltage > 230", created_by: agent ? null : 1, created_by_agent: agent, created_at: T0 });
    const waiting = [
      proposed("p1", "00:05:00", "00:09:00", "Labeller"),
      // On the label already, so it cannot be added.
      proposed("p2", "00:35:00", "00:36:00", null),
      proposed("p3", "01:10:00", "01:12:00", null),
    ];
    vi.mocked(dojoApi.pendingLabels).mockResolvedValue({ items: waiting });
    vi.mocked(dojoApi.proposeLabelsByRule).mockResolvedValue({ items: [waiting[2]!], skipped: 1, truncated: false, replaced: 0 });
    vi.mocked(dojoApi.acceptPendingLabels).mockResolvedValue({ items: [] });
    vi.mocked(dojoApi.dismissPendingLabels).mockResolvedValue(undefined);
    mount("/designs?dataset=d1");
    const list = await screen.findByRole("list", { name: "Pending labels" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    within(items[0]!).getByText(/Hot · by Labeller/);
    within(items[1]!).getByText(/by you/);
    screen.getByText("Series: Voltage, Current. Combine comparisons with and, or and not, as in a Gate step. Each series keeps its last value until its next one.");

    fireEvent.change(screen.getByRole("textbox", { name: "Condition" }), { target: { value: "Voltage > 230" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "At least (min)" }), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "Find intervals" }));
    await waitFor(() => expect(dojoApi.proposeLabelsByRule).toHaveBeenCalledWith("d1",
      { condition: "Voltage > 230", note: "", min_duration_seconds: 120, merge_gap_seconds: 0 }));
    expect(await screen.findByText("One interval found, 1 more on a label already.")).toBeTruthy();

    fireEvent.click(within(items[0]!).getByRole("button", { name: "Add as label" }));
    await waitFor(() => expect(dojoApi.acceptPendingLabels).toHaveBeenCalledWith("d1", { items: [{ id: "p1" }] }));

    fireEvent.click(within(items[1]!).getByRole("button", { name: "Adjust" }));
    expect(fromLocalInput((screen.getByLabelText("From") as HTMLInputElement).value)).toBe("2024-01-01T01:10:00.000Z");
    fireEvent.change(screen.getByLabelText("To"), { target: { value: toLocalInput("2024-01-01T01:15:00Z") } });
    fireEvent.click(screen.getByRole("button", { name: "Add proposed label" }));
    await waitFor(() => expect(dojoApi.acceptPendingLabels).toHaveBeenLastCalledWith("d1", { items: [
      { id: "p3", start_at: "2024-01-01T01:10:00.000Z", end_at: "2024-01-01T01:15:00.000Z", note: "" }] }));
    expect(dojoApi.createLabel).not.toHaveBeenCalled();

    const dismissAll = screen.getByRole("button", { name: "Dismiss all" }) as HTMLButtonElement;
    await waitFor(() => expect(dismissAll.disabled).toBe(false));
    fireEvent.click(dismissAll);
    await waitFor(() => expect(dojoApi.dismissPendingLabels).toHaveBeenCalledWith("d1", { ids: ["p1", "p2", "p3"] }));
  });

  it("looks for no recorded alarms on an uploaded dataset", async () => {
    vi.mocked(dojoApi.dataset).mockResolvedValue({ ...dataset, origin: "csv",
      series: dataset.series.map(item => ({ ...item, reading_id: null })) });
    mount("/designs?dataset=d1");
    await screen.findByRole("button", { name: "Mark in the chart" });
    expect(screen.queryByRole("region", { name: "Recorded alarms" })).toBeNull();
    expect(dojoApi.labelSuggestions).not.toHaveBeenCalled();
  });

  it("exports dataset CSV and toggles hidden labels for agents", async () => {
    vi.mocked(dojoApi.exportDatasetCsv).mockResolvedValue(new Blob(["timestamp,Voltage\n"]));
    vi.mocked(dojoApi.changeDataset).mockResolvedValue({ ...dataset, labels_hidden: true });
    const createUrl = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:dataset");
    const revokeUrl = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      mount("/designs?dataset=d1");
      await screen.findByRole("heading", { name: "Pump trips" });
      fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
      await waitFor(() => expect(dojoApi.exportDatasetCsv).toHaveBeenCalledWith("d1", true));
      expect(click).toHaveBeenCalled();

      const toggle = screen.getByRole("button", { name: "Hide labels from agents" });
      expect(toggle.getAttribute("aria-pressed")).toBe("false");
      fireEvent.click(toggle);
      await waitFor(() => expect(dojoApi.changeDataset).toHaveBeenCalledWith("d1", { labels_hidden: true }));
      const hidden = await screen.findByRole("button", { name: "Labels hidden from agents" });
      expect(hidden.getAttribute("aria-pressed")).toBe("true");
      expect(screen.getByText(/· labels hidden from agents/)).toBeTruthy();
    } finally {
      createUrl.mockRestore();
      revokeUrl.mockRestore();
      click.mockRestore();
    }
  });

  it("lets guests export CSV while hiding the holdout toggle, and marks holdout datasets in the list", async () => {
    vi.mocked(dojoApi.datasets).mockResolvedValue({
      items: [{ ...dataset, labels_hidden: true }], next_offset: null,
    });
    access.guest = true;
    mount("/designs?view=datasets");
    await screen.findByRole("link", { name: "Pump trips" });
    expect(screen.getByText(/labels hidden/)).toBeTruthy();
    cleanup();
    mount("/designs?dataset=d1");
    await screen.findByRole("heading", { name: "Pump trips" });
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /labels from agents/i })).toBeNull();
  });

  it("passes hide_labels from CSV and recorded-history import dialogs", async () => {
    vi.mocked(dojoApi.importCsv).mockResolvedValue({ ...dataset, id: "csv-1", labels_hidden: true });
    vi.mocked(dojoApi.importHistory).mockResolvedValue({ ...dataset, id: "hist-1", labels_hidden: true });
    mount("/designs?view=datasets");
    fireEvent.click(await screen.findByRole("button", { name: "Upload CSV" }));
    const csvDialog = await screen.findByRole("dialog", { name: "Upload CSV" });
    const fileInput = csvDialog.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(fileInput, { target: { files: [new File(["t,a\n1,2\n"], "holdout.csv", { type: "text/csv" })] } });
    fireEvent.click(within(csvDialog).getByRole("checkbox", { name: "Hide labels from agent keys" }));
    fireEvent.click(within(csvDialog).getByRole("button", { name: "Upload" }));
    await waitFor(() => expect(dojoApi.importCsv).toHaveBeenCalledWith(
      expect.any(File), expect.objectContaining({ name: "holdout", hide_labels: true }),
    ));

    cleanup();
    mount("/designs?view=datasets");
    fireEvent.click(await screen.findByRole("button", { name: "Copy recorded readings" }));
    const historyDialog = await screen.findByRole("dialog", { name: "Copy recorded readings" });
    fireEvent.click(within(historyDialog).getByRole("checkbox", { name: "Hide labels from agent keys" }));
    fireEvent.click(within(historyDialog).getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(dojoApi.importHistory).toHaveBeenCalledWith(
      expect.objectContaining({ hide_labels: true }),
    ));
  });

  it("explains the missing permission instead of showing datasets", async () => {
    access.allowed = false;
    mount("/designs?view=datasets");
    await screen.findByRole("heading", { name: "Designs are not open to you" });
    expect(dojoApi.datasets).not.toHaveBeenCalled();
  });

  it("lets manage_monitors members open Graphs without use_dojo and hides Datasets", async () => {
    access.allowed = false;
    access.monitors = true;
    mount("/designs?view=datasets");
    expect(await screen.findByRole("region", { name: "Graph composer" })).toBeTruthy();
    expect(screen.queryByRole("tab", { name: "Datasets" })).toBeNull();
    expect(dojoApi.datasets).not.toHaveBeenCalled();

    cleanup();
    mount("/designs?dataset=d1");
    await screen.findByRole("heading", { name: "Designs are not open to you" });
    expect(dojoApi.dataset).not.toHaveBeenCalled();
  });

  it("offers Ask in chat from DatasetDetail when manage_monitors is granted", async () => {
    access.allowed = true;
    access.monitors = true;
    const router = createMemoryRouter([
      { path: "/designs", element: <DojoWorkspace /> },
      { path: "/chat", element: <p>Chat</p> },
    ], { initialEntries: ["/designs?dataset=d1"] });
    render(<RouterProvider router={router} />);
    fireEvent.click(await screen.findByRole("button", { name: "Ask in chat" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/chat"));
    expect(router.state.location.search).toBe("?dataset=d1&label=Pump%20trips");
  });
});
