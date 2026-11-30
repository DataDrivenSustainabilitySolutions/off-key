// @vitest-environment node
import { describe, expect, it } from "vitest";
import { createEmptySystem } from "@/domain/system/systemDocument";
import { SystemLiveTelemetry } from "@/domain/system/systemLiveTelemetry";
import { buildNavigationIndex } from "@/domain/system/navigationIndex";
import { anomalyCount, brokerProblem, readingState, readingWatchers } from "@/domain/system/sourceState";
import type { ReadingActivitySource } from "@/domain/system/readingActivity";
import type { ActiveService } from "@/types/monitoring";
import type { SystemRuntime } from "@/types/system";
import { mqttConnection } from "./support/fixtures/system";

const now = Date.parse("2026-11-30T12:00:00Z");
const reading = (id: string) => ({ id, label: id, broker_id: "broker", topic: `room/${id}`, value_type: "number" as const, category: "Environment" });
const document = { ...createEmptySystem(), brokers: [mqttConnection({ id: "broker", label: "Broker", host: "localhost" })],
  readings: [reading("temperature"), reading("humidity")] };
const index = buildNavigationIndex(document);
const node = index.nodes.get(index.objectKeys.get("temperature")![0]!)!;

function source({ recorded = true, fresh = true, broker = "connected" } = {}): ReadingActivitySource {
  const runtime: SystemRuntime = { mode: "collection", message: "", collection_revision: 1, collection: { status: "applied" },
    ingress: { revision: 1, status: "applied", sources: { broker: { state: broker } },
      readings: fresh ? { temperature: { fresh_received_at: new Date(now - 1_000).toISOString() } } : {} },
    bindings: { temperature: { broker_id: "broker", policy: { mode: recorded ? "original" : "off", interval_seconds: 10 } } } };
  return { runtime, telemetry: new SystemLiveTelemetry(), liveStreamIds: [] };
}
const monitor = (id: string, reading_ids: string[], alarms_24h = 0, active = true) =>
  ({ id, reading_ids, alarms_24h, active, operational_status: { stage: "running" } }) as unknown as ActiveService;

describe("source circle", () => {
  it.each([
    ["receiving", source(), [], { tone: "live", filled: true, monitors: 0 }],
    ["waiting", source({ fresh: false }), [], { tone: "live", filled: false }],
    ["off", source({ recorded: false, fresh: false }), [], { tone: "off", filled: false }],
    ["anomaly while receiving", source(), [monitor("m", ["temperature"], 3)], { tone: "anomaly", filled: true }],
    ["anomaly while silent", source({ fresh: false }), [monitor("m", ["temperature"], 1)], { tone: "anomaly", filled: false }],
    ["watched but silent", source({ fresh: false }), [monitor("m", ["temperature"])], { tone: "problem", filled: false, monitors: 1 }],
    ["watched and receiving", source(), [monitor("m", ["temperature"]), monitor("n", ["temperature"])], { tone: "live", filled: true, monitors: 2 }],
    ["stopped monitors are ignored", source({ fresh: false }), [monitor("m", ["temperature"], 5, false)], { tone: "live", filled: false }],
  ] as const)("%s", (_, activity, services, expected) => {
    expect(readingState(node, activity, undefined, now, readingWatchers(services))).toMatchObject(expected);
  });

  it("rings and names the monitors that watch a reading", () => {
    const state = readingState(node, source(), undefined, now, readingWatchers([monitor("m", ["temperature"]), monitor("n", ["temperature"])]));
    expect(state.label).toMatch(/Watched by 2 monitors\.$/);
  });

  it("counts each monitor's anomalies once across the readings it watches", () => {
    const watchers = readingWatchers([monitor("joint", ["temperature", "humidity"], 4), monitor("single", ["humidity"], 2)]);
    expect(anomalyCount(["temperature"], watchers)).toBe(4);
    expect(anomalyCount(["temperature", "humidity"], watchers)).toBe(6);
  });

  it("shows a broker circle only while its connection fails", () => {
    expect(brokerProblem(source().runtime, "broker")).toBeUndefined();
    expect(brokerProblem(source({ broker: "reconnecting" }).runtime, "broker")).toMatchObject({ tone: "problem", filled: false });
    expect(brokerProblem(source({ broker: "error" }).runtime, "broker")?.label).toBe("The broker cannot be reached.");
  });
});
