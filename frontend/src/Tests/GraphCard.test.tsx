import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GraphPart, LibraryComponentView } from "@/types/api.generated";
import { libraryOf, parseGraph, type Graph, type LibraryEntry } from "../features/composer/graph";
import { BUILT_IN_ENTRIES } from "../features/composer/graphMeta";
import { GraphPreviewSvg } from "../features/composer/GraphPreviewSvg";
import { GraphCard } from "../features/conversations/GraphCard";
import ovenGraphText from "../features/composer/fixtures/oven.graph.json?raw";

const auth = { can: vi.fn<(permission: string) => boolean>(() => true) };
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => auth }));

const loadLiveLibraryEntries = vi.fn<() => Promise<LibraryEntry[]>>(async () => []);
const getComponent = vi.fn<(id: string) => Promise<LibraryComponentView>>();
const startMonitor = vi.fn();

vi.mock("../features/composer/api", async () => {
  const actual = await vi.importActual<typeof import("../features/composer/api")>("../features/composer/api");
  return {
    ...actual,
    composerApi: {
      ...actual.composerApi,
      loadLiveLibraryEntries: (...args: unknown[]) => loadLiveLibraryEntries(...(args as [])),
      getComponent: (id: string) => getComponent(id),
      startMonitor: (...args: unknown[]) => startMonitor(...args),
    },
  };
});

vi.mock("../features/composer/ComposerCanvas", () => ({
  ComposerCanvas: ({ graph, readOnly, onSelect }: {
    graph: Graph;
    readOnly?: boolean;
    onSelect: (id?: string) => void;
  }) => (
    <div data-testid="mock-composer-canvas" data-readonly={String(Boolean(readOnly))}>
      {graph.nodes.map(node => (
        <button key={node.id} type="button" onClick={() => onSelect(node.id)}>
          Select {node.id}
        </button>
      ))}
    </div>
  ),
}));

vi.mock("../features/composer/StartMonitorPanel", () => ({
  StartMonitorPanel: ({ initialDisplayName, initialBindings, onClose }: {
    initialDisplayName?: string;
    initialBindings?: Record<string, string[]>;
    onClose: () => void;
  }) => (
    <div data-testid="mock-start-monitor-panel">
      <span>Start panel for {initialDisplayName}</span>
      <span>Bindings: {JSON.stringify(initialBindings)}</span>
      <button type="button" onClick={onClose}>Close panel</button>
    </div>
  ),
}));

const OVEN_GRAPH = parseGraph(ovenGraphText);

function renderCard(part: GraphPart) {
  return render(
    <MemoryRouter>
      <GraphCard part={part} />
    </MemoryRouter>,
  );
}

describe("GraphPreviewSvg & GraphCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    auth.can.mockReturnValue(true);
    loadLiveLibraryEntries.mockResolvedValue([]);
  });

  it("renders a static SVG DAG preview for multi-input branching graphs", () => {
    const library = libraryOf(BUILT_IN_ENTRIES);
    const { container } = render(<GraphPreviewSvg graph={OVEN_GRAPH} library={library} />);
    const svg = container.querySelector("svg.cp-svg-preview");
    expect(svg).toBeTruthy();
    expect(svg?.getAttribute("viewBox")).toMatch(/^-?\d+ -?\d+ \d+ \d+$/);

    // Renders every input and node label from the branching oven graph.
    expect(svg?.textContent).toContain("zone-1, zone-2, zone-3");
    expect(svg?.textContent).toContain("exhaust temperature");
    expect(svg?.textContent).toContain("Rolling mean");
    expect(svg?.textContent).toContain("Z-score");
    expect(svg?.textContent).toContain("CUSUM drift");
    expect(svg?.textContent).toContain("MAD score");

    // Renders a Bezier wire path for every wire in the DAG.
    expect(svg?.querySelectorAll("g.cp-svg-wires path").length).toBe(OVEN_GRAPH.wires.length);
  });

  it("shows replay verdict, label accuracy, Designs link, and opens the interactive inspection overlay", () => {
    const part: GraphPart = {
      type: "graph",
      saved_graph_id: "g-oven",
      name: "Oven guard",
      graph: OVEN_GRAPH as unknown as Record<string, unknown>,
      bindings: { zones: ["oven/z1", "oven/z2"], exhaust: ["oven/exhaust"] },
      replay: {
        ticks: 1440,
        passed: true,
        fired_count: 3,
        fired_per_day: 3.0,
        label_evaluation: {
          total_labels: 4,
          caught: 3,
          missed: 1,
          false_firings: 0,
          precision: 1.0,
          recall: 0.75,
          detection_delays_seconds: [12, 18, 24],
        },
      },
    };

    renderCard(part);

    expect(screen.getByRole("heading", { name: "Oven guard" })).toBeTruthy();
    expect(screen.getByText(/2 inputs · 4 steps/)).toBeTruthy();
    expect(screen.getByText(/Ready for shadow · 2 components need review before live/)).toBeTruthy();
    expect(screen.getByText("Replay passed")).toBeTruthy();
    expect(screen.getByText(/Fired 3 times \(3\.0\/day\)/)).toBeTruthy();

    const accuracy = screen.getByLabelText("Replay accuracy");
    expect(within(accuracy).getByText("100%")).toBeTruthy();
    expect(within(accuracy).getByText("75% (3/4)")).toBeTruthy();
    expect(within(accuracy).getByText("18 s")).toBeTruthy();

    expect(screen.getByRole("link", { name: /Edit in Designs/ }).getAttribute("href")).toBe("/designs?saved=g-oven");

    // Click the SVG preview to open the full-viewport interactive inspection overlay.
    fireEvent.click(screen.getByRole("button", { name: "Inspect Oven guard interactively" }));
    const dialog = screen.getByRole("dialog", { name: "Inspect Oven guard" });
    expect(within(dialog).getByTestId("mock-composer-canvas").getAttribute("data-readonly")).toBe("true");

    // Selecting a node shows its card & settings in the inspector sidebar.
    fireEvent.click(within(dialog).getByRole("button", { name: "Select smooth" }));
    expect(within(dialog).getByRole("region", { name: "Step details" })).toBeTruthy();

    // Pressing Escape closes the overlay.
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Inspect Oven guard" })).toBeNull();

    // Clicking Start monitor opens the overlay directly into StartMonitorPanel with bindings pre-filled.
    fireEvent.click(screen.getByRole("button", { name: "Start monitor" }));
    const startDialog = screen.getByRole("dialog", { name: "Inspect Oven guard" });
    expect(within(startDialog).getByText("Start panel for Oven guard")).toBeTruthy();
    expect(within(startDialog).getByText(/oven\/z1/)).toBeTruthy();
  });

  it("loads live library standing for agent-authored components waiting for review", async () => {
    const customEntry: LibraryEntry = {
      component: "slow-drift@1.0.0",
      digest: "sha256:custom",
      builtIn: false,
      source: { path: "components/slow-drift/src/lib.rs", text: "// drift" },
      id: "sha256:comp-1",
      stage: "tested",
      reviewedFor: [],
      promotions: [
        {
          id: 7,
          component_id: "sha256:comp-1",
          from_stage: "tested",
          to_stage: "reviewed",
          target: "live",
          level: "reviewer",
          state: "waiting",
          requested_by: "Claude",
          decided_by: null,
          replay_id: null,
          note: "Ready",
          created_at: "2026-12-21T00:00:00Z",
          decided_at: null,
        },
      ],
      author: { kind: "agent", name: "Claude" },
      card: {
        title: "Slow drift",
        description: "Detects gradual baseline drift.",
        role: "rule",
        category: "Drift",
        version: "1.0.0",
        learns: false,
        inputs: [{ name: "value", type: "value", shape: "per-feature", description: "Reading" }],
        outputs: [{ name: "alarm", type: "alarm", shape: "per-feature", description: "Fires on drift" }],
        settings: [],
      },
    };
    loadLiveLibraryEntries.mockResolvedValue([customEntry]);

    const part: GraphPart = {
      type: "graph",
      name: "Drift watch",
      graph: {
        format: "aberration.graph/1",
        title: "Drift watch",
        inputs: [{ id: "reading", reading: { source: "s", entity: "e", field: "f" } }],
        nodes: [{ id: "drift", component: "slow-drift@1.0.0", settings: {} }],
        wires: [{ from: "reading", to: "drift.value" }],
      },
    };

    renderCard(part);

    await waitFor(() => {
      expect(screen.getByText(/1 component is waiting for review before live/)).toBeTruthy();
    });
    const list = screen.getByRole("list", { name: "Custom components in this graph" });
    expect(within(list).getByText("Slow drift")).toBeTruthy();
    expect(within(list).getByText("Waiting review")).toBeTruthy();
  });

  it("renders a plain fallback when the graph payload is malformed", () => {
    renderCard({ type: "graph", name: "Broken graph", graph: { not: "a graph" } });
    expect(screen.getByRole("heading", { name: "Broken graph" })).toBeTruthy();
    expect(screen.getByText("This graph could not be displayed.")).toBeTruthy();
  });
});
