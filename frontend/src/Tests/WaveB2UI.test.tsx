import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { buildMonitoringIndex } from "@/domain/monitoring/serviceModel";
import { createEmptySystem } from "@/domain/system/systemDocument";
import { bindingsReady, suggestBindings, valueTypeFits } from "@/features/pipelines/bindings";
import { normalizeDefinition, normalizeLayout, type PipelineCatalog, type PipelineValidation } from "@/features/pipelines/contracts";
import { featuresView } from "@/features/pipelines/features";
import type { GraphDocument } from "@/features/pipelines/model";
import { PipelineDesignSettings } from "@/features/pipelines/PipelineDesignSettings";
import { PipelineInputBindings } from "@/features/pipelines/PipelineInputBindings";
import { PipelineReadingPicker } from "@/features/pipelines/PipelineReadingPicker";
import { addReading, setSlotValueType, targetInputs } from "@/features/pipelines/slots";
import { SystemStructureEditor } from "@/features/workspace/SystemStructureEditor";
import type { ActiveService } from "@/types/monitoring";
import type { SystemDocument, SystemRuntime } from "@/types/system";

function mixedSystem(): { document: SystemDocument; runtime: SystemRuntime } {
  const document: SystemDocument = {
    ...createEmptySystem("Plant"),
    brokers: [
      { id: "mqtt-1", label: "Plant MQTT", protocol: "mqtt", host: "mqtt.example.test", port: 1883, transport: "tcp", tls: false },
      { id: "http-1", label: "Weather HTTP", protocol: "http", host: "api.example.test", port: 443, transport: "tcp", tls: true },
      { id: "push-1", label: "Edge Push", protocol: "push", host: "", port: 443, transport: "tcp", tls: false },
    ],
    devices: [
      { id: "pump-1", label: "Pump 1", kind: "pump", broker_id: "mqtt-1" },
    ],
    readings: [
      { id: "temp", label: "Temperature", broker_id: "mqtt-1", device_id: "pump-1", topic: "plant/pump1", payload_pointer: "/temp", value_type: "number", unit: "C", category: "Thermal" },
      { id: "running", label: "Running", broker_id: "mqtt-1", device_id: "pump-1", topic: "plant/pump1", payload_pointer: "/running", value_type: "boolean", category: "State" },
      { id: "mode", label: "Mode", broker_id: "mqtt-1", device_id: "pump-1", topic: "plant/pump1", payload_pointer: "/mode", value_type: "text", category: "State" },
      { id: "batch", label: "Batch", broker_id: "mqtt-1", device_id: "pump-1", topic: "plant/pump1", payload_pointer: "/batch", value_type: "identifier", category: "Context" },
    ],
  };
  const runtime: SystemRuntime = {
    mode: "configured_only",
    message: "Configured",
    bindings: Object.fromEntries(document.readings.map((stream) => [stream.id, { policy: { mode: "original" as const, interval_seconds: 10 } }])),
  };
  return { document, runtime };
}

describe("Wave B2 UI — MQTT source timestamp pointer", () => {
  it("shows and saves Source timestamp on MQTT streams, preserves it across HTTP, and clears it for push", async () => {
    const { document } = mixedSystem();
    const onSave = vi.fn().mockResolvedValue(true);
    const onDone = vi.fn();

    render(
      <SystemStructureEditor
        document={document}
        revision={4}
        kind="stream"
        entityId="temp"
        canEdit
        saving={false}
        saveError=""
        onSave={onSave}
        onDone={onDone}
      />,
    );

    const timestampInput = screen.getByLabelText("Source timestamp") as HTMLInputElement;
    expect(timestampInput.value).toBe("");
    fireEvent.change(timestampInput, { target: { value: "/observed_at" } });

    // Switching MQTT -> HTTP keeps timestamp_pointer intact.
    fireEvent.change(screen.getByLabelText("Connection"), { target: { value: "http-1" } });
    expect((screen.getByLabelText("Source timestamp") as HTMLInputElement).value).toBe("/observed_at");

    // Switching back HTTP -> MQTT keeps timestamp_pointer intact and saves it.
    fireEvent.change(screen.getByLabelText("Connection"), { target: { value: "mqtt-1" } });
    expect((screen.getByLabelText("Source timestamp") as HTMLInputElement).value).toBe("/observed_at");

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    const saved = onSave.mock.calls[0]![0] as SystemDocument;
    expect(saved.readings.find((stream) => stream.id === "temp")?.timestamp_pointer).toBe("/observed_at");

    // Switching to Push clears timestamp_pointer and hides the field.
    fireEvent.change(screen.getByLabelText("Connection"), { target: { value: "push-1" } });
    expect(screen.queryByLabelText("Source timestamp")).toBeNull();
    fireEvent.change(screen.getByLabelText("Connection"), { target: { value: "mqtt-1" } });
    expect((screen.getByLabelText("Source timestamp") as HTMLInputElement).value).toBe("");
  });
});

describe("Wave B2 UI — discrete context streams in monitoring and pipelines", () => {
  it("indexes discrete streams alongside numeric streams while keeping default targetInputs numeric", () => {
    const { document, runtime } = mixedSystem();
    const service: ActiveService = {
      id: "mon-1",
      reading_ids: ["temp", "mode"],
      active: true,
      monitoring_strategy: "adaptive_stream",
      model_type: "aberrant_knn",
      operational_status: { stage: "operational", message_count: 10, processed_message_count: 10, is_stale: false },
    };
    const index = buildMonitoringIndex(document, runtime, [service]);
    const target = index.targets[0]!;

    expect(target.inputs.map((input) => [input.stream.id, input.stream.value_type])).toEqual([
      ["temp", "number"],
      ["running", "boolean"],
      ["mode", "text"],
      ["batch", "identifier"],
    ]);
    expect(index.inputs.get("mon-1")?.map((input) => input.stream.id)).toEqual(["temp", "mode"]);
    expect(index.byStream.get("mode")).toEqual(new Set(["mon-1"]));

    // Quick-start defaults stay numeric-only.
    const initial = targetInputs(target);
    expect(initial?.slots).toEqual([{ id: "temperature", label: "Temperature", unit: "C" }]);
    expect(initial?.bindings).toEqual({ temperature: "temp" });

    // Adding a discrete reading preserves its value_type on the created slot.
    const added = addReading(initial!.slots, initial!.bindings, target.inputs[2]!);
    expect(added.slots).toEqual([
      { id: "temperature", label: "Temperature", unit: "C" },
      { id: "mode", label: "Mode", unit: null, value_type: "text" },
    ]);
    expect(added.bindings).toEqual({ temperature: "temp", mode: "mode" });

    // setSlotValueType sets discrete types and omits number.
    const switched = setSlotValueType(added.slots, "temperature", "boolean");
    expect(switched[0]?.value_type).toBe("boolean");
    const restored = setSlotValueType(switched, "temperature", "number");
    expect("value_type" in restored[0]!).toBe(false);
  });

  it("enforces value_type matching in bindings and PipelineInputBindings", () => {
    const { document, runtime } = mixedSystem();
    const target = buildMonitoringIndex(document, runtime, []).targets[0]!;
    const slots = [
      { id: "temperature", label: "Temperature", unit: "C" },
      { id: "running", label: "Running", unit: null, value_type: "boolean" as const },
      { id: "mode", label: "Mode", unit: null, value_type: "text" as const },
    ];

    expect(valueTypeFits("boolean", "boolean")).toBe(true);
    expect(valueTypeFits("boolean", "number")).toBe(false);
    expect(valueTypeFits(undefined, "number")).toBe(true);

    expect(suggestBindings(slots, target)).toEqual({ temperature: "temp", running: "running", mode: "mode" });
    expect(bindingsReady(slots, target, { temperature: "temp", running: "running", mode: "mode" }, () => false)).toBe(true);
    expect(bindingsReady(slots, target, { temperature: "mode", running: "running", mode: "temp" }, () => false)).toBe(false);

    const onChange = vi.fn();
    const onSlotsChange = vi.fn();
    render(
      <PipelineInputBindings
        slots={slots.slice(0, 2)}
        target={target}
        bindings={{ temperature: "temp", running: "running" }}
        disabled={false}
        owned={() => false}
        onChange={onChange}
        onSlotsChange={onSlotsChange}
      />,
    );

    const runningSelect = screen.getByLabelText("Reading for Running") as HTMLSelectElement;
    const tempOption = [...runningSelect.options].find((option) => option.value === "temp")!;
    expect(tempOption.disabled).toBe(true);
    expect(tempOption.textContent).toContain("type mismatch");

    // Adding a discrete text reading via Add reading propagates value_type.
    fireEvent.change(screen.getByLabelText("Add reading"), { target: { value: "mode" } });
    expect(onSlotsChange).toHaveBeenCalledWith(
      [
        { id: "temperature", label: "Temperature", unit: "C" },
        { id: "running", label: "Running", unit: null, value_type: "boolean" },
        { id: "mode", label: "Mode", unit: null, value_type: "text" },
      ],
      { temperature: "temp", running: "running", mode: "mode" },
    );
  });

  it("shows discrete type tags in PipelineReadingPicker and edits slot value_type in PipelineDesignSettings", () => {
    const { document, runtime } = mixedSystem();
    const target = buildMonitoringIndex(document, runtime, []).targets[0]!;
    const onPick = vi.fn();
    render(
      <PipelineReadingPicker
        target={target}
        selected={["temp"]}
        disabled={false}
        owned={() => false}
        onChange={onPick}
      />,
    );
    expect(screen.getByText("boolean")).not.toBeNull();
    expect(screen.getByText("text")).not.toBeNull();
    expect(screen.getByText("identifier")).not.toBeNull();

    const graph: GraphDocument = {
      definition: normalizeDefinition({
        input_slots: [
          { id: "temperature", label: "Temperature", unit: "C" },
          { id: "mode", label: "Mode", unit: null, value_type: "text" },
        ],
        nodes: [
          { id: "input", kind: "source", component: "source.aligned" },
          { id: "model", kind: "detector", component: "detector:aberrant_knn" },
          { id: "policy", kind: "policy", component: "policy.quantile" },
          { id: "output", kind: "output", component: "output.evidence" },
        ],
        edges: [
          { source: "input", target: "model" },
          { source: "model", target: "policy" },
          { source: "policy", target: "output" },
        ],
      }),
      layout: normalizeLayout({}),
    };
    const onGraphChange = vi.fn();
    render(
      <PipelineDesignSettings
        document={graph}
        catalog={{ version: 1, components: [] } as unknown as PipelineCatalog}
        readOnly={false}
        onChange={onGraphChange}
      />,
    );

    const modeType = screen.getByLabelText("Value type for mode") as HTMLSelectElement;
    expect(modeType.value).toBe("text");
    fireEvent.change(modeType, { target: { value: "identifier" } });
    expect(onGraphChange).toHaveBeenCalledTimes(1);
    const updated = onGraphChange.mock.calls[0]![0] as GraphDocument;
    expect(updated.definition.input_slots[1]?.value_type).toBe("identifier");
  });

  it("excludes discrete context columns from detector input rows and unused numeric warnings in featuresView", () => {
    const definition = normalizeDefinition({
      input_slots: [
        { id: "temperature", label: "Temperature", unit: "C" },
        { id: "mode", label: "Mode", value_type: "text" },
      ],
      nodes: [
        { id: "input", kind: "source", component: "source.aligned" },
        { id: "gate", kind: "transform", component: "prepare.gate", params: { condition: 'mode == "run"' } },
        { id: "model", kind: "detector", component: "detector:aberrant_knn" },
        { id: "policy", kind: "policy", component: "policy.quantile" },
        { id: "output", kind: "output", component: "output.evidence" },
      ],
      edges: [
        { source: "input", target: "gate" },
        { source: "gate", target: "model" },
        { source: "model", target: "policy" },
        { source: "policy", target: "output" },
      ],
    });
    const report = {
      features: {
        input: [
          { name: "temperature", slots: ["temperature"], value_type: "number" },
          { name: "mode", slots: ["mode"], value_type: "text" },
        ],
        gate: [
          { name: "temperature", slots: ["temperature"], previous: "input.temperature", value_type: "number" },
          { name: "mode", slots: ["mode"], previous: "input.mode", value_type: "text" },
        ],
      },
      provenance_complete: true,
    } as unknown as PipelineValidation;

    const view = featuresView(definition, report);
    expect(view.rows.map((row) => row.name)).toEqual(["temperature"]);
    expect(view.unused).toEqual([]);
  });
});
