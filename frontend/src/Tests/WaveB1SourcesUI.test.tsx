import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  createEmptySystem,
  mergeDiscoveredEntities,
  validateSystemDocument,
} from "@/domain/system/systemDocument";
import { brokerRecording } from "@/domain/system/sourceState";
import { systemApi } from "@/domain/system/systemApi";
import { SystemStructureEditor } from "@/features/workspace/SystemStructureEditor";
import { SourceCredentialsSection } from "@/features/workspace/SourceCredentialsSection";
import { PushTokensSection } from "@/features/catalogue/PushTokensSection";
import { SourceDiscoveryDialog } from "@/features/catalogue/SourceDiscoveryDialog";
import type { SystemDocument } from "@/types/system";

vi.mock("@/domain/system/systemApi", () => ({
  systemApi: {
    listCredentials: vi.fn(),
    upsertCredential: vi.fn(),
    deleteCredential: vi.fn(),
    rotateCredentialKek: vi.fn(),
    listIngestTokens: vi.fn(),
    createIngestToken: vi.fn(),
    revokeIngestToken: vi.fn(),
    discoverSource: vi.fn(),
  },
}));

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(systemApi.listCredentials).mockResolvedValue([]);
  vi.mocked(systemApi.listIngestTokens).mockResolvedValue([]);
});

describe("Wave B1 domain helpers", () => {
  it("validates push connections with empty host and rejects remote host or credential_ref", () => {
    const valid = validateSystemDocument({
      ...createEmptySystem("Plant"),
      brokers: [
        {
          id: "push-1",
          label: "Edge Push",
          protocol: "push",
          host: "",
          port: 1883,
          transport: "tcp",
          tls: false,
        },
      ],
    });
    expect(valid.brokers[0]?.protocol).toBe("push");
    expect(valid.brokers[0]?.host).toBe("");

    expect(() =>
      validateSystemDocument({
        ...createEmptySystem("Plant"),
        brokers: [
          {
            id: "push-bad",
            label: "Bad Push",
            protocol: "push",
            host: "example.com",
            port: 1883,
            transport: "tcp",
            tls: false,
          },
        ],
      }),
    ).toThrow(/remote host/i);

    expect(() =>
      validateSystemDocument({
        ...createEmptySystem("Plant"),
        brokers: [
          {
            id: "push-bad2",
            label: "Bad Push 2",
            protocol: "push",
            host: "",
            port: 1883,
            transport: "tcp",
            tls: false,
            credential_ref: "cred-1",
          },
        ],
      }),
    ).toThrow(/scoped ingest tokens/i);
  });

  it("reports push broker status as Recording or Not recorded without getting stuck on Starting", () => {
    expect(brokerRecording(undefined, 0, "push")).toBe("Not recorded");
    expect(brokerRecording(undefined, 3, "push")).toBe("Recording");
    expect(brokerRecording(undefined, 3, "mqtt")).toBe("Starting");
  });

  it("merges discovered devices and streams while skipping duplicates and reusing matching device labels", () => {
    const base: SystemDocument = {
      ...createEmptySystem("Plant"),
      brokers: [
        {
          id: "b1",
          label: "Plant MQTT",
          protocol: "mqtt",
          host: "broker.local",
          port: 1883,
          transport: "tcp",
          tls: false,
        },
      ],
      devices: [
        { id: "dev-existing", label: "Pump 1", kind: "device", broker_id: "b1" },
      ],
      readings: [
        {
          id: "r-existing",
          label: "Temp",
          broker_id: "b1",
          device_id: "dev-existing",
          topic: "plant/pump1/telemetry",
          payload_pointer: "/temp",
          value_type: "number",
          category: "Other",
        },
      ],
    };

    const merged = mergeDiscoveredEntities(
      base,
      "b1",
      [
        { id: "d1", label: "Pump 1", kind: "device" },
        { id: "d2", label: "Pump 2", kind: "device" },
      ],
      [
        {
          topic: "plant/pump1/telemetry",
          payload_pointer: "/temp",
          value_type: "number",
          label: "Temp",
          device_id: "d1",
          sample_value: 42.5,
          sample_count: 2,
        },
        {
          topic: "plant/pump1/telemetry",
          payload_pointer: "/pressure",
          value_type: "number",
          label: "Pressure",
          device_id: "d1",
          sample_value: 3.2,
          sample_count: 2,
        },
        {
          topic: "plant/pump2/power",
          payload_pointer: null,
          value_type: "number",
          label: "Power",
          device_id: "d2",
          sample_value: 11.4,
          sample_count: 1,
        },
      ],
    );

    expect(merged.devices).toHaveLength(2);
    expect(merged.readings).toHaveLength(3);
    const pressure = merged.readings.find((item) => item.payload_pointer === "/pressure");
    expect(pressure?.device_id).toBe("dev-existing");
    const power = merged.readings.find((item) => item.topic === "plant/pump2/power");
    expect(power?.device_id).not.toBe("dev-existing");
  });
});

describe("SystemStructureEditor push & credential suggestions", () => {
  it("creates a push connection without remote host fields and labels push readings as Metric name", async () => {
    const onSave = vi.fn().mockResolvedValue(true);
    const onDone = vi.fn();
    const { unmount } = render(
      <SystemStructureEditor
        document={createEmptySystem("Plant")}
        kind="connection"
        revision={1}
        canEdit
        saving={false}
        saveError=""
        onSave={onSave}
        onDone={onDone}
      />,
    );

    fireEvent.change(screen.getByLabelText("connection name"), {
      target: { value: "Edge Push" },
    });
    fireEvent.change(screen.getByLabelText("Connection type"), {
      target: { value: "push" },
    });

    expect(screen.queryByLabelText("Broker host")).toBeNull();
    expect(screen.queryByLabelText("Credential reference")).toBeNull();
    expect(screen.getByText("POST /v1/ingest")).toBeTruthy();
    expect(screen.getByText("POST /v1/ingest/otlp")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    const savedDoc = onSave.mock.calls[0]![0] as SystemDocument;
    expect(savedDoc.brokers[0]).toMatchObject({
      label: "Edge Push",
      protocol: "push",
      host: "",
    });
    unmount();

    // Adding a reading to that push connection labels topic as Metric name and hides Payload field
    render(
      <SystemStructureEditor
        document={savedDoc}
        kind="stream"
        revision={2}
        canEdit
        saving={false}
        saveError=""
        onSave={vi.fn().mockResolvedValue(true)}
        onDone={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Metric name")).toBeTruthy();
    expect(screen.queryByLabelText("Payload field")).toBeNull();
  });

  it("populates protocol-filtered DB credential suggestions via datalist", async () => {
    vi.mocked(systemApi.listCredentials).mockResolvedValue([
      {
        id: "plant-mqtt",
        protocol: "mqtt",
        kind: "userpass",
        username: "edge",
        secret_hint: "••••1234",
        kek_id: "abc",
        needs_rotation: false,
        created_at: "2026-12-12T00:00:00Z",
        updated_at: "2026-12-12T00:00:00Z",
      },
      {
        id: "weather-http",
        protocol: "http",
        kind: "bearer",
        secret_hint: "••••9999",
        kek_id: "abc",
        needs_rotation: false,
        created_at: "2026-12-12T00:00:00Z",
        updated_at: "2026-12-12T00:00:00Z",
      },
    ]);

    render(
      <SystemStructureEditor
        document={createEmptySystem("Plant")}
        kind="connection"
        revision={1}
        canEdit
        saving={false}
        saveError=""
        onSave={vi.fn().mockResolvedValue(true)}
        onDone={vi.fn()}
      />,
    );

    await waitFor(() =>
      expect(
        screen.getByLabelText("Credential reference").getAttribute("list"),
      ).toBe("source-credential-suggestions"),
    );
    const list = document.getElementById("source-credential-suggestions")!;
    expect(Array.from(list.querySelectorAll("option")).map((o) => o.value)).toEqual([
      "plant-mqtt",
    ]);
  });
});

describe("SourceCredentialsSection", () => {
  it("lists, saves, rotates stale keys, and deletes credentials with confirmation", async () => {
    vi.mocked(systemApi.listCredentials).mockResolvedValue([
      {
        id: "plant-mqtt",
        protocol: "mqtt",
        kind: "userpass",
        username: "collector",
        secret_hint: "••••5678",
        kek_id: "old",
        needs_rotation: true,
        created_at: "2026-12-12T00:00:00Z",
        updated_at: "2026-12-12T00:00:00Z",
      },
    ]);
    vi.mocked(systemApi.upsertCredential).mockResolvedValue({
      id: "api-token",
      protocol: "http",
      kind: "bearer",
      secret_hint: "••••9999",
      kek_id: "new",
      needs_rotation: false,
      created_at: "2026-12-12T00:00:00Z",
      updated_at: "2026-12-12T00:00:00Z",
    });
    vi.mocked(systemApi.rotateCredentialKek).mockResolvedValue({
      primary_kek_id: "new",
      rotated: 1,
      already_current: 1,
    });
    vi.mocked(systemApi.deleteCredential).mockResolvedValue(undefined);

    render(<SourceCredentialsSection canEdit />);

    await screen.findByText("plant-mqtt");
    expect(screen.getByRole("button", { name: "Rotate key" })).toBeTruthy();

    // Add HTTP bearer credential
    fireEvent.click(screen.getByRole("button", { name: "Add credential" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Credential name"), {
      target: { value: "api-token" },
    });
    fireEvent.change(within(dialog).getByLabelText("Protocol"), {
      target: { value: "http" },
    });
    fireEvent.change(within(dialog).getByLabelText("Token"), {
      target: { value: "secret-bearer-9999" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save credential" }));

    await waitFor(() =>
      expect(systemApi.upsertCredential).toHaveBeenCalledWith("api-token", {
        protocol: "http",
        kind: "bearer",
        token: "secret-bearer-9999",
      }),
    );
    await screen.findByText("api-token");

    // Rotate KEK
    vi.mocked(systemApi.listCredentials).mockResolvedValueOnce([
      {
        id: "api-token",
        protocol: "http",
        kind: "bearer",
        secret_hint: "••••9999",
        kek_id: "new",
        needs_rotation: false,
        created_at: "2026-12-12T00:00:00Z",
        updated_at: "2026-12-12T00:00:00Z",
      },
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Rotate key" }));
    await waitFor(() => expect(systemApi.rotateCredentialKek).toHaveBeenCalledTimes(1));

    // Delete credential shows 409 conflict detail when still referenced
    vi.mocked(systemApi.deleteCredential).mockRejectedValueOnce(
      new Error("Credential is still referenced by saved source 'plant-http'."),
    );
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const deleteDialog = await screen.findByRole("dialog", { name: /Delete credential/ });
    fireEvent.click(within(deleteDialog).getByRole("button", { name: "Delete credential" }));
    await screen.findByText(/still referenced by saved source/i);
  });
});

describe("PushTokensSection", () => {
  it("creates a scoped token, reveals it once, and revokes it after confirmation", async () => {
    vi.mocked(systemApi.listIngestTokens).mockResolvedValue([]);
    vi.mocked(systemApi.createIngestToken).mockResolvedValue({
      id: "tok-1",
      connection_id: "push-1",
      name: "Edge Gateway",
      token_hint: "xyz9",
      created_at: "2026-12-12T00:00:00Z",
      token: "offkey_ingest_secret_value_xyz9",
    });
    vi.mocked(systemApi.revokeIngestToken).mockResolvedValue(undefined);

    render(<PushTokensSection connectionId="push-1" canEdit />);
    await screen.findByText("No ingest tokens yet");

    fireEvent.click(screen.getByRole("button", { name: "New token" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Token name"), {
      target: { value: "Edge Gateway" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create token" }));

    const revealed = (await screen.findByLabelText(
      "Scoped bearer token",
    )) as HTMLInputElement;
    expect(revealed.value).toBe("offkey_ingest_secret_value_xyz9");

    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    await screen.findByText("Edge Gateway");

    fireEvent.click(screen.getByRole("button", { name: "Revoke" }));
    const confirmDialog = await screen.findByRole("dialog", { name: /Revoke token/ });
    fireEvent.click(
      within(confirmDialog).getByRole("button", { name: "Revoke token" }),
    );
    await waitFor(() =>
      expect(systemApi.revokeIngestToken).toHaveBeenCalledWith("push-1", "tok-1"),
    );
  });
});

describe("SourceDiscoveryDialog", () => {
  it("runs MQTT discovery, marks existing readings disabled, and saves newly selected readings", async () => {
    const doc: SystemDocument = {
      ...createEmptySystem("Plant"),
      brokers: [
        {
          id: "b1",
          label: "Plant MQTT",
          protocol: "mqtt",
          host: "broker.local",
          port: 1883,
          transport: "tcp",
          tls: false,
        },
      ],
      devices: [],
      readings: [
        {
          id: "r1",
          label: "Existing Temp",
          broker_id: "b1",
          topic: "plant/pump/temp",
          value_type: "number",
          category: "Other",
        },
      ],
    };
    vi.mocked(systemApi.discoverSource).mockResolvedValue({
      protocol: "mqtt",
      connection_id: "b1",
      devices: [{ id: "dev-pump", label: "Plant Pump", kind: "device" }],
      streams: [
        {
          topic: "plant/pump/temp",
          payload_pointer: null,
          value_type: "number",
          label: "Temp",
          device_id: "dev-pump",
          sample_value: 40.2,
          sample_count: 3,
        },
        {
          topic: "plant/pump/vibration",
          payload_pointer: "/rms",
          value_type: "number",
          label: "RMS",
          device_id: "dev-pump",
          sample_value: 1.8,
          sample_count: 2,
        },
      ],
      messages_inspected: 5,
      truncated: false,
      errors: [],
      duration_ms: 420,
    });
    const onSave = vi.fn().mockResolvedValue(true);
    const onClose = vi.fn();

    render(
      <SourceDiscoveryDialog
        open
        connection={doc.brokers[0]!}
        document={doc}
        revision={7}
        onSave={onSave}
        onClose={onClose}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Run discovery" }));
    await screen.findByText(/Discovered readings \(2\)/);

    const checkboxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(checkboxes[0]!.disabled).toBe(true);
    expect(checkboxes[1]!.checked).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Add 1 reading" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    const saved = onSave.mock.calls[0]![0] as SystemDocument;
    expect(saved.readings).toHaveLength(2);
    expect(saved.readings[1]?.topic).toBe("plant/pump/vibration");
    expect(saved.readings[1]?.payload_pointer).toBe("/rms");
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
