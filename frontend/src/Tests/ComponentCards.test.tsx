import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement } from "react";
import { ThemeProvider } from "@/components/theme-provider";
import type { LibraryComponentView, ReplayView } from "@/types/api.generated";
import { envelope, firedLine, fuelLine, readCard } from "@/features/conversations/component-model";

const { library, charts, auth } = vi.hoisted(() => ({
  library: { list: vi.fn(), read: vi.fn(), replay: vi.fn(), requestReview: vi.fn(), decideReview: vi.fn() },
  charts: [] as Array<{ description: string; option: unknown }>,
  auth: { can: ((permission: string) => permission === "manage_monitors") as (permission: string) => boolean },
}));
vi.mock("@/features/conversations/api", () => ({ libraryApi: library }));
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ ...auth, isGuest: false }) }));
vi.mock("@/features/charts/EChart", () => ({
  EChart: ({ accessibleDescription, option }: { accessibleDescription: string; option: unknown }) => {
    charts.push({ description: accessibleDescription, option });
    return <div role="img" aria-label={accessibleDescription} />;
  },
}));

const { ComponentCard, ReplayCard } = await import("@/features/conversations/ComponentCards");

const show = (card: ReactElement) => render(<MemoryRouter><ThemeProvider defaultTheme="light">{card}</ThemeProvider></MemoryRouter>);

const SNEAKY = "<img src=x onerror=alert(1)>";

function component(changes: Partial<LibraryComponentView> = {}): LibraryComponentView {
  return {
    id: "sha256:abc", name: "slow-drift", version: 2, stage: "tested", title: "Slow drift", role: "rule",
    build_state: "built", written_by: "agent", author_name: "Claude Code", parent_id: "sha256:old",
    wasm_digest: "sha256:wasm", created_at: "2026-12-18T10:00:00Z",
    source: `use aberration_guest::prelude::*;\n// ${SNEAKY}\ncomponent!(SlowDrift);`,
    card: {
      title: "Slow drift", description: `Fires when the mean creeps. ${SNEAKY}`, role: "rule", version: "0.2.0",
      inputs: [{ name: "x", type: "value", description: "The reading" }],
      outputs: [{ name: "drift", type: "event", description: "When it crept" }],
      settings: [{ name: "window", description: "Ticks to average", kind: { integer: { min: 2, max: 500, default: 30 } } }],
    },
    build_log: "warning: unused variable", build_seconds: 0.6, conversation_id: "c1", diff: null,
    versions: [], replays: [], promotions: [], reviewed_for: [],
    ...changes,
  };
}

function replay(changes: Partial<ReplayView> = {}): ReplayView {
  return {
    id: "r1", component_id: "sha256:abc", bindings: { x: "plant-b/supply_temp" }, settings: {},
    start: "2026-12-11T10:00:00Z", end: "2026-12-18T10:00:00Z", ticks: 2016, passed: true, failure: null,
    summary: {
      fired: [{ time: 1766052000000, port: "drift", reason: "mean rose 3.1 K", strength: 0.8, attributions: [] }],
      fired_count: 7,
      inputs: { x: [[1766000000000, 40, 42], [1766003000000, 41, 41]] },
      outputs: {},
      fuel: { median: 3153, p99: 7519, max: 8120, budget: 1000000, series: [[1766000000000, 3500], [1766003000000, 8120]] },
    },
    seconds: 0.08, requested_by: "Claude Code", created_at: "2026-12-18T10:01:00Z",
    ...changes,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  charts.length = 0;
  auth.can = (permission: string) => permission === "manage_monitors";
  library.read.mockResolvedValue(component());
  library.replay.mockResolvedValue(replay());
});

describe("the component model", () => {
  it("reads only what a card says in the shapes it expects", () => {
    expect(readCard(null)).toBeNull();
    const card = readCard({ title: 5, inputs: "x", outputs: [{ name: "y", type: "score" }, 3],
      settings: [{ name: "pick", kind: { choice: { options: ["a", "b"], default: "a" } } }, { name: "on", kind: { boolean: { default: true } } }] });
    expect(card?.title).toBe("");
    expect(card?.inputs).toEqual([]);
    expect(card?.outputs).toEqual([{ name: "y", detail: "score", description: "" }, { name: "", detail: "", description: "" }]);
    expect(card?.settings.map(setting => setting.detail)).toEqual(["one of a, b; default a", "yes or no; default yes"]);
  });

  it("keeps both ends of a bucket so a spike stays drawn", () => {
    expect(envelope([[1, 2, 5], [2, 3, 3]])).toEqual([[1, 2], [1, 5], [2, 3]]);
  });

  it("says fuel and firing in words", () => {
    expect(fuelLine({ median: 3153, p99: 7519, max: 8120, budget: 1000000, series: [] }))
      .toBe("Fuel per tick: median 3,153, 99th percentile 7,519, most 8,120 (0.8% of the 1,000,000 a tick may burn).");
    expect(firedLine(0)).toBe("It never fired.");
    expect(firedLine(1)).toBe("It fired once.");
    expect(firedLine(12)).toBe("It fired 12 times.");
  });
});

describe("the component card", () => {
  it("marks agent-written code and shows its card, source and build as plain text", async () => {
    const { container } = show(<ComponentCard id="sha256:abc" />);
    const card = await screen.findByRole("region", { name: "Component: Slow drift" });
    expect(within(card).getByText("slow-drift v2")).toBeTruthy();
    expect(within(card).getByText(/Written by an agent \(Claude Code\)/)).toBeTruthy();
    expect(within(card).getByText(/Tested: ran every tick/)).toBeTruthy();
    expect(within(card).getByText("window")).toBeTruthy();
    expect(within(card).getByText(/integer from 2 to 500; default 30/)).toBeTruthy();
    expect(within(card).getByText(/component!\(SlowDrift\)/)).toBeTruthy();
    expect(within(card).getByText("warning: unused variable")).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
    expect(within(card).getByText(/^Fires when the mean creeps\./u).textContent).toBe(`Fires when the mean creeps. ${SNEAKY}`);
    expect(within(card).getByText(/only in the sealed sandbox/u)).toBeTruthy();
    expect(within(card).getByRole("link", { name: "Open in composer" }).getAttribute("href")).toBe("/designs?component=sha256%3Aabc");
    expect(within(card).getByRole("button", { name: "Export .rs" })).toBeTruthy();
    expect(library.read).toHaveBeenCalledWith("sha256:abc", expect.any(AbortSignal));
  });

  it("lets a curator request shadow review directly from the chat component card", async () => {
    library.requestReview.mockResolvedValue({
      id: 4, component_id: "sha256:abc", from_stage: "tested", to_stage: "reviewed", target: "shadow",
      level: "ask", state: "waiting", requested_by: "Dana", decided_by: null, replay_id: "r1",
      note: null, created_at: "2026-12-18T10:02:00Z", decided_at: null,
    });
    show(<ComponentCard id="sha256:abc" />);
    const button = await screen.findByRole("button", { name: "Request shadow review" });
    fireEvent.click(button);
    await waitFor(() => expect(library.requestReview).toHaveBeenCalledWith("sha256:abc", { target: "shadow" }));
    await waitFor(() => expect(library.read).toHaveBeenCalledTimes(2));
  });

  it("says when a version did not build", async () => {
    library.read.mockResolvedValue(component({ build_state: "failed", card: null, stage: "draft", build_log: "error[E0425]" }));
    show(<ComponentCard id="sha256:abc" />);
    expect(await screen.findByText(/It did not build/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Component: slow-drift" })).toBeTruthy();
    expect(screen.getByText(/Draft: no replay has run every tick yet/u)).toBeTruthy();
    expect(screen.getByText("error[E0425]")).toBeTruthy();
  });

  it("names a member as the author and says what a review allowed", async () => {
    library.read.mockResolvedValue(component({ written_by: "member", author_name: "Dana", stage: "reviewed", reviewed_for: ["shadow"],
      build_state: "failed" }));
    show(<ComponentCard id="sha256:abc" />);
    expect(await screen.findByText("Written by Dana")).toBeTruthy();
    expect(screen.queryByText(/Written by an agent/u)).toBeNull();
    expect(screen.getByText("A review let it into shadow.")).toBeTruthy();
    expect(screen.getByText(/The compiler's messages are below/u)).toBeTruthy();
  });

  it("shows why it could not be read", async () => {
    library.read.mockRejectedValue(new Error("No component sha256:abc"));
    show(<ComponentCard id="sha256:abc" />);
    expect((await screen.findByRole("status")).textContent).toContain("No component sha256:abc");
  });
});

describe("the replay card", () => {
  it("shows where it fired and the fuel per tick", async () => {
    show(<ReplayCard componentId="sha256:abc" replayId="r1" />);
    const card = await screen.findByRole("region", { name: "Replay of Slow drift" });
    expect(within(card).getByText(/Written by an agent \(Claude Code\)/u)).toBeTruthy();
    expect(within(card).getByText(/Tested: ran every tick/u)).toBeTruthy();
    expect(within(card).getByText("Fired (the first 1)")).toBeTruthy();
    expect(within(card).getByText(/2,016 ticks from/)).toBeTruthy();
    expect(within(card).getByText("It fired 7 times.")).toBeTruthy();
    const fired = within(card).getByRole("list", { name: "Where it fired" });
    expect(fired.textContent).toContain("mean rose 3.1 K");
    expect(fired.textContent).toContain("and 6 more");
    expect(within(card).getByText(/Fuel per tick: median 3,153/)).toBeTruthy();
    const values = charts.find(chart => chart.description.startsWith("The replayed values"))!;
    expect(JSON.stringify(values.option)).toContain("Fired");
    expect(charts.some(chart => chart.description.startsWith("The most fuel"))).toBe(true);
    expect(library.replay).toHaveBeenCalledWith("sha256:abc", "r1", expect.any(AbortSignal));
  });

  it("names the tick a failed replay stopped at", async () => {
    library.replay.mockResolvedValue(replay({ passed: false, ticks: 4,
      failure: { tick: 4, time: 1766000000000, reason: "window must be at least 2" },
      summary: { fired: [], fired_count: 0, inputs: {}, outputs: {}, fuel: null } }));
    show(<ReplayCard componentId="sha256:abc" replayId="r1" />);
    expect(await screen.findByText(/At tick 4/)).toBeTruthy();
    expect(screen.getByText(/window must be at least 2/)).toBeTruthy();
    expect(screen.getByText("Stopped with a failure")).toBeTruthy();
    expect(screen.getByText("It never fired.")).toBeTruthy();
    expect(screen.queryByText(/Fuel per tick/)).toBeNull();
  });
});
