import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { systemApi } from "@/domain/system/systemApi";
import { composerApi, mergeLibraryEntries, toLibraryEntry } from "@/features/composer/api";
import { CardView } from "@/features/composer/CardView";
import { StartMonitorPanel } from "@/features/composer/StartMonitorPanel";
import { parseGraph } from "@/features/composer/graph";
import exampleText from "@/features/composer/fixtures/oven.graph.json?raw";
import type { LibraryComponentView } from "@/types/api.generated";
import type { SystemSnapshot } from "@/types/system";

const EXAMPLE = parseGraph(exampleText);

const SNAPSHOT: SystemSnapshot = {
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
    readings: [
      { id: "r-z1", label: "Zone 1 temp", broker_id: "b1", topic: "oven/z1", value_type: "number", category: "temp" },
      { id: "r-z2", label: "Zone 2 temp", broker_id: "b1", topic: "oven/z2", value_type: "number", category: "temp" },
      { id: "r-z3", label: "Zone 3 temp", broker_id: "b1", topic: "oven/z3", value_type: "number", category: "temp" },
      { id: "r-ex", label: "Exhaust temp", broker_id: "b1", topic: "oven/ex", value_type: "number", category: "temp" },
      { id: "r-state", label: "Door state", broker_id: "b1", topic: "oven/door", value_type: "text", category: "state" },
    ],
  },
  runtime: {
    mode: "collection",
    message: "ok",
    bindings: {
      "r-z1": { policy: { mode: "original", interval_seconds: 1 } },
      "r-z2": { policy: { mode: "original", interval_seconds: 1 } },
      "r-z3": { policy: { mode: "original", interval_seconds: 1 } },
      "r-ex": { policy: { mode: "original", interval_seconds: 1 } },
    },
  },
};

const BUILT_COMPONENT: LibraryComponentView = {
  id: "comp-1",
  name: "custom-zscore",
  version: 2,
  stage: "reviewed",
  title: "Custom Z-score",
  role: "rule",
  build_state: "built",
  written_by: "agent",
  author_name: "Monitor agent",
  parent_id: null,
  wasm_digest: `sha256:${"a".repeat(64)}`,
  created_at: "2026-01-01T00:00:00Z",
  source: "// rust source",
  card: {
    title: "Custom Z-score",
    description: "Flags values above threshold",
    role: "rule",
    category: "zscore",
    version: "0.2.0",
    inputs: [{ name: "x", description: "input", type: "value", shape: "per-feature" }],
    outputs: [{ name: "alarm", description: "alarm", type: "event", shape: "per-feature" }],
    settings: [],
    learns: false,
  },
  build_log: null,
  build_seconds: 1.2,
  conversation_id: null,
  diff: null,
  versions: [],
  replays: [],
  promotions: [],
  reviewed_for: ["shadow", "live"],
};

describe("composer live API integration", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("converts built LibraryComponentView into LibraryEntry with curation standing and merges with built-ins", () => {
    const entry = toLibraryEntry(BUILT_COMPONENT);
    expect(entry).not.toBeNull();
    expect(entry?.component).toBe("custom-zscore@0.2.0");
    expect(entry?.digest).toBe(BUILT_COMPONENT.wasm_digest);
    expect(entry?.author).toEqual({ kind: "agent", name: "Monitor agent" });
    expect(entry?.builtIn).toBe(false);
    expect(entry?.id).toBe("comp-1");
    expect(entry?.stage).toBe("reviewed");
    expect(entry?.reviewedFor).toEqual(["shadow", "live"]);

    const unbuilt = toLibraryEntry({ ...BUILT_COMPONENT, build_state: "unbuilt" });
    expect(unbuilt).toBeNull();

    const merged = mergeLibraryEntries([], [entry!]);
    expect(merged).toHaveLength(1);
    expect(merged[0]!.component).toBe("custom-zscore@0.2.0");
  });

  it("lets curators approve waiting reviews, request new reviews, and export Rust source from CardView", async () => {
    const decideSpy = vi.spyOn(composerApi, "decideReview").mockResolvedValue({
      id: 9,
      component_id: "comp-1",
      from_stage: "tested",
      to_stage: "reviewed",
      target: "live",
      level: "ask",
      state: "approved",
      requested_by: "Monitor agent",
      decided_by: "Dana",
      replay_id: "r1",
      note: "Looks clean",
      created_at: "2026-01-01T00:00:00Z",
      decided_at: "2026-01-01T01:00:00Z",
    });
    const onRefresh = vi.fn();
    const waitingEntry = toLibraryEntry({
      ...BUILT_COMPONENT,
      stage: "tested",
      reviewed_for: [],
      promotions: [{
        id: 9,
        component_id: "comp-1",
        from_stage: "tested",
        to_stage: "reviewed",
        target: "live",
        level: "ask",
        state: "waiting",
        requested_by: "Monitor agent",
        decided_by: null,
        replay_id: "r1",
        note: "Ready for production",
        created_at: "2026-01-01T00:00:00Z",
        decided_at: null,
      }],
    })!;

    render(<CardView entry={waitingEntry} canCurate onRefresh={onRefresh} />);

    expect(screen.getByText(/Waiting for live review/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Export .rs" })).toBeTruthy();
    fireEvent.change(screen.getByRole("textbox", { name: "Review note (optional)" }), { target: { value: "Looks clean" } });
    fireEvent.click(screen.getByRole("button", { name: "Approve live" }));

    await waitFor(() => expect(decideSpy).toHaveBeenCalledWith("comp-1", 9, { decision: "approve", note: "Looks clean" }));
    expect(onRefresh).toHaveBeenCalledWith("comp-1");
  });

  it("binds catalogue numeric readings and starts a shadow or live component-graph monitor", async () => {
    vi.spyOn(systemApi, "get").mockResolvedValue(SNAPSHOT);
    const startSpy = vi.spyOn(composerApi, "startMonitor").mockResolvedValue({
      monitor_id: "mon-graph-42",
      display_name: "Oven zones and exhaust",
      reading_ids: ["r-z1", "r-z2", "r-z3", "r-ex"],
      shadow: true,
      stage: "tested",
      pending_models: [],
    });

    render(<MemoryRouter><StartMonitorPanel graph={EXAMPLE} disabled={false} onClose={() => {}} /></MemoryRouter>);

    await waitFor(() => {
      expect(screen.getAllByRole("option", { name: /Zone 1 temp/ }).length).toBeGreaterThan(0);
    });

    // Non-numeric reading ("Door state") is excluded from numeric reading options.
    expect(screen.queryByRole("option", { name: /Door state/ })).toBeNull();

    const submit = screen.getByRole("button", { name: "Start shadow monitor" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);

    fireEvent.change(screen.getByRole("combobox", { name: "zones reading 1" }), { target: { value: "r-z1" } });
    fireEvent.change(screen.getByRole("combobox", { name: "zones reading 2" }), { target: { value: "r-z2" } });
    fireEvent.change(screen.getByRole("combobox", { name: "zones reading 3" }), { target: { value: "r-z3" } });
    fireEvent.change(screen.getByRole("combobox", { name: "exhaust reading 1" }), { target: { value: "r-ex" } });

    expect(submit.disabled).toBe(false);
    fireEvent.click(submit);

    await waitFor(() => {
      expect(startSpy).toHaveBeenCalledTimes(1);
    });
    expect(startSpy).toHaveBeenCalledWith({
      display_name: "Oven zones and exhaust",
      graph: EXAMPLE,
      bindings: {
        zones: ["r-z1", "r-z2", "r-z3"],
        exhaust: ["r-ex"],
      },
      shadow: true,
      max_stale_ms: null,
    });
    const status = await screen.findByRole("status");
    expect(status.textContent).toContain("mon-graph-42");
    expect(screen.getByRole("link", { name: "Open monitor" }).getAttribute("href")).toBe("/?service=mon-graph-42");
  });
});
