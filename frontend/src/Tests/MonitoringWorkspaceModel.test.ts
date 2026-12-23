// @vitest-environment node
import { describe, expect, it } from "vitest";
import { buildMonitoringIndex, readingTargetId, serviceName, servicesForScope } from "@/domain/monitoring/serviceModel";
import { serviceState } from "@/lib/monitor-state";
import { readingHistoryKey } from "@/domain/readings/readingHistoryCache";
import { createEmptySystem } from "@/domain/system/systemDocument";
import type { SystemDocument, SystemRuntime } from "@/types/system";
import type { ActiveService, OperationalStage } from "@/types/monitoring";

const monitor = (id: string, streamIds: string[], stage: OperationalStage = "operational"): ActiveService => ({
  id, reading_ids: streamIds, active: true,
  monitoring_strategy: "adaptive_stream", model_type: "aberrant_knn",
  operational_status: { stage, message_count: 40, processed_message_count: 35, is_stale: false },
});
function fixture(count = 2) {
  const document: SystemDocument = { ...createEmptySystem(),
    brokers: Array.from({ length: count }, (_, index) => ({ id: `broker-${index}`, label: "Same broker label", protocol: "mqtt", host: `broker-${index}.test`, port: 1883, transport: "tcp", tls: false })),
    devices: Array.from({ length: count }, (_, index) => ({ id: `entity-${index}`, label: `Room ${index}`, broker_id: `broker-${index}`, kind: "generic" })),
    readings: Array.from({ length: count * 20 }, (_, index) => ({ id: `reading-${index}`, label: `Measurement ${index}`, topic: `arbitrary/room/value-${index}`,
      value_type: "number", category: "Environment", broker_id: `broker-${Math.floor(index / 20)}`, device_id: `entity-${Math.floor(index / 20)}` })),
  };
  const runtime: SystemRuntime = { mode: "configured_only", message: "Configured", bindings: Object.fromEntries(document.readings.map(stream => [stream.id, { policy: { mode: "off", interval_seconds: 10 } }])) };
  return { document, runtime };
}

describe("monitoring workspace identity and scale", () => {
  it.each([
    ["inputs_stalled", "No recent inputs"],
    ["inference_stalled", "No recent evaluations"],
    ["persistence_stalled", "Persistence delayed"],
  ] as const)("shows %s even while runtime heartbeats are current", (field, label) => {
    const service = monitor("one", []);
    service.operational_status.activity = {
      stale_after_seconds: {}, missing_reading_ids: [], stale_reading_ids: [],
      inputs_stalled: false, inference_stalled: false, persistence_stalled: false,
      [field]: true,
    };
    expect(serviceState(service)).toMatchObject({ label, category: "attention" });
  });

  it("maps inputs through the server's stream ids when broker labels repeat", () => {
    const { document, runtime } = fixture();
    const services = [monitor("first", ["reading-0"]), monitor("second", ["reading-20"])];
    const index = buildMonitoringIndex(document, runtime, services);
    expect(index.targets).toHaveLength(2);
    expect(index.inputs.get("first")?.map(input => input.stream.id)).toEqual(["reading-0"]);
    expect(servicesForScope(services, index, ["reading-20"])).toEqual([services[1]]);
    expect(servicesForScope(services, index)).toBe(services);
    expect(servicesForScope(services, index, [])).toEqual([]);
    document.brokers[0]!.label = "Renamed broker";
    const renamed = buildMonitoringIndex(document, runtime, services);
    expect(renamed.byStream.get("reading-0")).toEqual(new Set(["first"]));
    expect(serviceName(services[0]!, renamed.inputs.get("first")!)).toBe("Renamed broker / Room 0 · Adaptive");
    expect(serviceName({ ...services[0]!, display_name: "Personal name" }, renamed.inputs.get("first")!)).toBe("Personal name");
  });

  it("offers the readings of each device, and a broker's readings without a device", () => {
    const { document, runtime } = fixture(1);
    document.readings[19] = { ...document.readings[19]!, device_id: undefined };
    const index = buildMonitoringIndex(document, runtime, []);
    expect(index.targets.map(target => [target.id, target.inputs.length])).toEqual([["broker:broker-0", 1], ["device:entity-0", 19]]);
    expect(readingTargetId(document.readings[0]!)).toBe("device:entity-0");
  });

  it("keys a reading's history anew when it is recorded for another device", () => {
    const { document } = fixture(1);
    const reading = document.readings[0]!;
    const connection = document.brokers[0]!;
    const recorded = readingHistoryKey(connection, reading, { device_id: "entity-0" });
    expect(readingHistoryKey(connection, reading, { device_id: "entity-0" })).toBe(recorded);
    expect(readingHistoryKey(connection, reading, { device_id: "entity-1" })).not.toBe(recorded);
    expect(readingHistoryKey(connection, reading, { device_id: null })).not.toBe(recorded);
    expect(readingHistoryKey(connection, reading)).not.toBe(readingHistoryKey(connection, reading, { device_id: null }));
  });

  it("distinguishes push sources by broker id and requires a host for pull sources", () => {
    const { document } = fixture(1);
    const reading = document.readings[0]!;
    const push = { ...document.brokers[0]!, protocol: "push" as const, host: "" };
    const first = readingHistoryKey(push, reading);
    expect(first).toBeDefined();
    expect(readingHistoryKey({ ...push, id: "another" }, reading)).not.toBe(first);
    expect(readingHistoryKey({ ...push, protocol: "mqtt" }, reading)).toBeUndefined();
    expect(readingHistoryKey({ ...push, protocol: "http" }, reading)).toBeUndefined();
  });

  it("keeps Off readings available to choose without claiming they are being collected", () => {
    const { document, runtime } = fixture(1);
    const index = buildMonitoringIndex(document, runtime, []);
    expect(index.targets[0]?.inputs).toHaveLength(20);
    expect(index.targets[0]?.inputs.every(input => input.binding.policy.mode === "off")).toBe(true);
    expect(buildMonitoringIndex(document, undefined, []).targets).toEqual([]);
  });

  it("ignores ids the catalogue no longer has and leaves unmapped services visible globally", () => {
    const { document, runtime } = fixture();
    const watched = Array.from({ length: 20 }, (_, index) => `reading-${index}`);
    const services = [monitor("legacy", [...watched, "removed"]), monitor("unmapped", [])];
    const index = buildMonitoringIndex(document, runtime, services);
    expect(index.inputs.get("legacy")).toHaveLength(20);
    expect(index.inputs.get("unmapped")).toEqual([]);
    expect(servicesForScope(services, index, ["reading-5"]).map(service => service.id)).toEqual(["legacy"]);
  });

  it("indexes 20,000 catalogue inputs and 1,000 services without expanding charts or losing scope", () => {
    const { document, runtime } = fixture(1000);
    const services = document.devices.map((device, index) => monitor(device.id, [`reading-${index * 20}`]));
    const index = buildMonitoringIndex(document, runtime, services);
    expect(index.targets).toHaveLength(1000);
    expect(index.inputs.size).toBe(1000);
    expect(servicesForScope(services, index, ["reading-19980"])[0]?.id).toBe("entity-999");
  });

  it("distinguishes learning, stale status, failures and stopped services without anomaly counts", () => {
    const service = monitor("one", [], "collecting_training");
    expect(serviceState(service)).toMatchObject({ label: "Learning", category: "preparing" });
    expect(serviceState({ ...service, operational_status: { ...service.operational_status, is_stale: true } })).toMatchObject({ label: "No recent status", category: "attention" });
    expect(serviceState({ ...service, operational_status: { ...service.operational_status, stage: "operational", coverage: {
      delivery: "best_effort", has_gaps: true, received_message_count: 1100,
      dropped_message_count: 100, dropped_by_reason: { rate_limit: 100 }, possible_gap_count: 0,
    } } })).toMatchObject({ label: "Coverage gap", category: "attention" });
    expect(serviceState({ ...service, operational_status: { ...service.operational_status, stage: "failed", is_stale: true } })).toMatchObject({ label: "Failed", tone: "danger" });
    expect(serviceState({ ...service, active: false })).toMatchObject({ label: "Stopped", category: "stopped" });
  });

  it("tells a shadow service from one that raises alarms, also while it learns", () => {
    const watching = monitor("one", []);
    expect(serviceState(watching)).toEqual({ label: "Watching", tone: "positive", category: "monitoring" });
    expect(serviceState({ ...watching, shadow: true })).toEqual({ label: "Shadow", tone: "neutral", category: "monitoring" });
    expect(serviceState({ ...monitor("one", [], "collecting_training"), shadow: true }).label).toBe("Learning · shadow");
    // What needs attention needs it in shadow too.
    expect(serviceState({ ...watching, shadow: true, operational_status: { ...watching.operational_status, is_stale: true } }))
      .toMatchObject({ label: "No recent status", category: "attention" });
  });
});
