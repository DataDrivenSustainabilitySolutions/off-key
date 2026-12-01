import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import MonitoringServiceDetail from "@/features/monitoring/MonitoringServiceDetail";
import { MonitoringServiceList } from "@/features/monitoring/MonitoringServiceList";
import { buildMonitoringIndex } from "@/domain/monitoring/serviceModel";
import { describeErase } from "@/domain/monitoring/endedMonitor";
import { createEmptySystem } from "@/domain/system/systemDocument";
import { apiUtils } from "@/lib/api-client";
import type { ActiveService } from "@/types/monitoring";

vi.mock("@/lib/api-client", async (original) => ({
  ...(await original<typeof import("@/lib/api-client")>()),
  apiUtils: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));

const status = { stage: "operational", message_count: 1, processed_message_count: 1, is_stale: false } as const;
const live: ActiveService = { id: "live", display_name: "Pump watch", reading_ids: [], active: true, operational_status: status };
const ended: ActiveService = { id: "ended", display_name: "Old pump watch", reading_ids: [], active: false,
  operational_status: { ...status, stage: "stopped" }, ended_at: "2026-11-30T10:00:00Z" };
const document = createEmptySystem();

function list() {
  return render(<MemoryRouter><MonitoringServiceList services={[live]} ended={[ended]} ready error=""
    index={buildMonitoringIndex(document, undefined, [live, ended])} favourites={new Set()}
    onFavourite={vi.fn()} onOpen={vi.fn()} onRetry={vi.fn()} /></MemoryRouter>);
}

function detail(service: ActiveService, onDeleted = vi.fn().mockResolvedValue(undefined)) {
  render(<MemoryRouter><MonitoringServiceDetail service={service} inputs={[]} document={document} canEdit favourite={false}
    onFavourite={vi.fn()} onRename={vi.fn()} onBack={vi.fn()} onDeleted={onDeleted} /></MemoryRouter>);
  return onDeleted;
}

async function choose(action: string) {
  const menu = screen.getByRole("button", { name: "Monitor actions" });
  fireEvent.pointerDown(menu, { button: 0, ctrlKey: false });
  fireEvent.click(await screen.findByRole("menuitem", { name: action }));
}

beforeEach(() => {
  vi.mocked(apiUtils.get).mockReset().mockResolvedValue({});
  vi.mocked(apiUtils.delete).mockReset().mockResolvedValue(undefined);
});

describe("ended monitors", () => {
  it("are counted only under Ended", () => {
    list();
    const counts = () => screen.getAllByRole("button", { pressed: false }).concat(screen.getAllByRole("button", { pressed: true }))
      .map(button => button.textContent).sort();
    expect(counts()).toEqual(["All 1", "Ended 1", "Preparing 0", "Stopped 0", "Watching 1"]);
    fireEvent.click(screen.getByRole("button", { name: /^Ended/ }));
    expect(screen.getByRole("button", { name: /^Ended/, pressed: true })).toBeTruthy();
    expect(screen.queryByText("No matching monitors.")).toBeNull();
  });

  it("show when they ended and erase their data after saying how much", async () => {
    vi.mocked(apiUtils.get).mockResolvedValue({ alarms: 3, results: 1200, runs: 2 });
    const onDeleted = detail(ended);
    expect(screen.queryByRole("button", { name: "Pin monitor" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Configuration" })).toBeNull();
    expect(screen.getByText("Ended", { selector: "dt" })).toBeTruthy();
    await choose("Erase its data");
    const dialog = await screen.findByRole("dialog", { name: "Erase the data of Old pump watch?" });
    expect(within(dialog).getByText(describeErase({ alarms: 3, results: 1200, runs: 2 }))).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Erase data" }));
    await waitFor(() => expect(onDeleted).toHaveBeenCalled());
    expect(apiUtils.delete).toHaveBeenCalledWith("/v1/monitors/ended/data");
  });

  it("can be erased together with the delete", async () => {
    const onDeleted = detail(live);
    await choose("Stop and remove monitor");
    const dialog = await screen.findByRole("dialog", { name: "Stop and remove monitor?" });
    expect(within(dialog).getByText(/stay under Ended until you erase them/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "Also erase its results and anomalies now" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove and erase" }));
    await waitFor(() => expect(onDeleted).toHaveBeenCalled());
    expect(vi.mocked(apiUtils.delete).mock.calls[0]![0]).toBe("/v1/monitors/live?erase=true");
  });
});

describe("the erase summary", () => {
  it("names the runs a monitor replaced only when there were any", () => {
    expect(describeErase({ alarms: 1, results: 1, runs: 1 })).toBe(
      "This erases 1 saved result and 1 anomaly, and removes it from Ended. This cannot be undone.");
    expect(describeErase({ alarms: 0, results: 2, runs: 3 })).toContain("from this monitor and the 2 runs it replaced");
  });
});
