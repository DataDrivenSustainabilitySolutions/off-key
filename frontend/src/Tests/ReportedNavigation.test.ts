// @vitest-environment node
import { describe, expect, it } from "vitest";
import { createEmptySystem } from "@/domain/system/systemDocument";
import { SystemLiveTelemetry } from "@/domain/system/systemLiveTelemetry";
import type { SystemDocument, SystemRuntime } from "@/types/system";
import { buildNavigationIndex, navigationRows, navigationTrail, searchNavigation } from "@/domain/system/navigationIndex";
import { reportedNavigationIndex } from "@/domain/system/reportedNavigation";
import { mqttConnection } from "./support/fixtures/system";

const now = Date.parse("2026-10-16T12:00:00Z");
const connection = (id: string) => mqttConnection({ id, label: id, host: "localhost" });
const stream = (id: string, topic: string, connectionId = "broker", deviceId?: string) => ({
  id, label: id, topic, broker_id: connectionId, device_id: deviceId, value_type: "number" as const, category: "Test",
});
function activity(document: SystemDocument, receiving: string[]) {
  const telemetry = new SystemLiveTelemetry();
  const runtime: SystemRuntime = { mode: "collection", message: "", collection_revision: 3, collection: { status: "applied" },
    ingress: { revision: 3, status: "applied", sources: Object.fromEntries(document.brokers.map(item => [item.id, { state: "connected" }])),
      readings: Object.fromEntries(receiving.map(id => [id, { fresh_received_at: new Date(now).toISOString() }])) },
    bindings: Object.fromEntries(document.readings.map(item => [item.id, { broker_id: item.broker_id,
      policy: { mode: "sample", interval_seconds: 3600 } }])) };
  return { telemetry, liveStreamIds: [], runtime };
}

describe("catalogue navigation of readings that sent data", () => {
  it("keeps complete paths to readings with a receipt or a recorded value and removes silent ones on parent topics", () => {
    const document: SystemDocument = { ...createEmptySystem(), brokers: [connection("broker"), connection("silent")],
      devices: [{ id: "room", label: "Room", kind: "sensor", broker_id: "broker" }],
      readings: [stream("parent", "site", "broker", "room"), stream("received", "site/branch/received", "broker", "room"),
        stream("recorded", "site/branch/recorded", "broker", "room"), stream("never", "site/branch/never", "broker", "room"),
        stream("elsewhere", "elsewhere", "silent")] };
    const index = buildNavigationIndex(document);
    const original = structuredClone(index);
    const source = activity(document, ["received"]);
    source.runtime.latest_readings = { recorded: { value: 1, received_at: "2026-10-01T00:00:00Z", is_snapshot: false } };
    const reported = reportedNavigationIndex(index, source);
    expect(reported.counts).toEqual({ connections: 1, devices: 1, topics: 2, readings: 2 });
    expect([...reported.objectKeys.keys()].sort()).toEqual(["broker", "received", "recorded", "room"]);
    const receivedKey = reported.objectKeys.get("received")![0]!;
    expect(navigationTrail(reported, receivedKey).map(node => node.label)).toEqual([document.label, "broker", "Room", "site", "branch", "received"]);
    expect(index).toEqual(original);
  });

  it("keeps a reading that went quiet long ago", () => {
    const document: SystemDocument = { ...createEmptySystem(), brokers: [connection("broker")], readings: [stream("quiet", "deep/path/reading")] };
    const index = buildNavigationIndex(document);
    const source = activity(document, []);
    source.runtime.ingress!.readings = { quiet: { fresh_received_at: "2026-01-01T00:00:00Z" } };
    expect(reportedNavigationIndex(index, source).counts.readings).toBe(1);
    expect(navigationRows(reportedNavigationIndex(index, activity(document, [])), index.rootKey)).toEqual([]);
  });

  it("retains the reporting device context when another context for the same device never sent data", () => {
    const document: SystemDocument = { ...createEmptySystem(), brokers: [connection("first"), connection("second")],
      devices: [{ id: "shared", label: "Shared device", kind: "sensor", broker_id: "first" }],
      readings: [stream("quiet", "reading", "first", "shared"), stream("active", "reading", "second", "shared")] };
    const index = buildNavigationIndex(document);
    const reported = reportedNavigationIndex(index, activity(document, ["active"]));
    expect(index.objectKeys.get("shared")).toHaveLength(2);
    expect(reported.objectKeys.get("shared")).toHaveLength(1);
    expect(reported.nodes.get(reported.objectKeys.get("shared")![0]!)?.connectionId).toBe("second");
  });

  it("filters before the search result limit so silent matches cannot hide a reading with data", () => {
    const document: SystemDocument = { ...createEmptySystem(), brokers: [connection("broker")],
      readings: Array.from({ length: 120 }, (_, position) => stream(`signal-${position}`, `signal/${position}`)) };
    const index = buildNavigationIndex(document);
    expect(searchNavigation(index, "signal").some(node => node.objectId === "signal-119")).toBe(false);
    const reported = reportedNavigationIndex(index, activity(document, ["signal-119"]));
    expect(searchNavigation(reported, "signal").map(node => node.objectId)).toContain("signal-119");
  });
});
