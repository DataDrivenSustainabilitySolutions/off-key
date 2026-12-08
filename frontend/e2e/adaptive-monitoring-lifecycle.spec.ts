import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";
import { connectAsync, type MqttClient } from "mqtt";
import { ingressOptions } from "./helpers/mqtt";

import { addTestCharger, removeTestCharger, fixtureTarget, fixtureReadingId } from "./helpers/collection";
import { zoomChart } from "./helpers/chart";
import { accessToken } from "./helpers/auth";
import {
  choosePipelineDetector,
  expectValidPipeline,
  openPipelineSettings,
} from "./helpers/pipelineNavigation";
import { openPipelineWorkspace } from "./helpers/pipelines";

const publish = async (
  client: MqttClient,
  topic: string,
  value: number,
  timestamp: string,
) => {
  const payload = JSON.stringify({
    payload: JSON.stringify(value),
    received_at: Date.parse(timestamp),
    upstream_retained: false,
  });
  await client.publishAsync(topic, payload, { qos: 0, retain: false });
};

type InputTimestamps = Record<"L1" | "L2", string>;

const publishCycle = async (
  client: MqttClient,
  topics: InputTimestamps,
  index: number,
  l1Time: number = Date.now(),
): Promise<InputTimestamps> => {
  const inputTimestamps = {
    L1: new Date(l1Time).toISOString(),
    L2: new Date(l1Time + 75).toISOString(),
  };
  await publish(
    client,
    topics.L1,
    index === 35 ? 100 : 1 + index / 100,
    inputTimestamps.L1,
  );
  await publish(
    client,
    topics.L2,
    index === 35 ? 50 : 2 + index / 100,
    inputTimestamps.L2,
  );
  return inputTimestamps;
};

interface ChartEvidence {
  monitor_id: string;
  timestamp: string;
  strategy: string;
  anomaly_score: number | null;
  threshold: number;
  input_timestamps: Record<string, string>;
}

test.describe("adaptive monitoring production lifecycle", () => {
  test.setTimeout(600_000);
  test.use({ actionTimeout: 30_000 });

  test("correlates held and refreshed readings without moving the chart viewport", async ({
    page,
    playwright,
  }) => {
    const deviceId = randomUUID();
    const l1Reading = fixtureReadingId(deviceId, "L1"), l2Reading = fixtureReadingId(deviceId, "L2");
    let serviceId: string | undefined;
    let authToken: string | null = null;
    let publisher: MqttClient | undefined;
    let eventTimeCursor = Date.now();
    const api = await playwright.request.newContext({
      baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:5173",
      timeout: 210_000,
    });

    try {
      const activePublisher = await connectAsync(
        process.env.MQTT_INGRESS_URL ?? "mqtt://127.0.0.1:1883",
        { ...ingressOptions(), clientId: `playwright-${deviceId}` },
      );
      publisher = activePublisher;
      await openPipelineWorkspace(page);
      authToken = await accessToken(page);
      expect(authToken).toBeTruthy();
      // Inject broker envelopes for precise delayed timestamps; the separate
      // ingress spec exercises actual scalar messages through EMQX sources.
      const inputs = await addTestCharger(
        api,
        authToken!,
        deviceId,
        deviceId,
        ["L1", "L2"],
      );
      if (!inputs.L1 || !inputs.L2)
        throw new Error("Missing catalog test topics");
      const topics = { L1: inputs.L1, L2: inputs.L2 };
      const expectedReadings = [l1Reading, l2Reading].sort();
      await publishCycle(activePublisher, topics, 0);
      // Monitor and evidence reads share one 60-per-minute budget per client
      // address with the open page, so these polls run every five seconds, and
      // a read that still meets 429 waits out the window and reads again.
      // Any other failure names its status instead of failing on the error body.
      const readJson = async <T>(path: string): Promise<T> => {
        for (;;) {
          const response = await api.get(path, {
            headers: { Authorization: `Bearer ${authToken}` },
          });
          if (response.status() === 429) {
            const retryAfter = Number(response.headers()["retry-after"]);
            await new Promise((resolve) =>
              setTimeout(resolve, (Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter : 5) * 1_000),
            );
            continue;
          }
          if (!response.ok()) {
            throw new Error(`GET ${path} returned ${response.status()}: ${await response.text()}`);
          }
          return (await response.json()) as T;
        }
      };
      const measurementsPath = (readingId: string) =>
        `/v1/readings/${encodeURIComponent(readingId)}/measurements`;
      const readRecordedReadings = async () =>
        (await Promise.all(expectedReadings.map(async (readingId) =>
          (await readJson<unknown[]>(`/api${measurementsPath(readingId)}?limit=1`)).length > 0
            ? [readingId] : []))).flat();
      const hasTelemetryAt = async (readingId: string, timestamp: string) =>
        (
          await readJson<Array<{ timestamp: string }>>(
            `/api${measurementsPath(readingId)}?limit=1000`,
          )
        ).some((row) => Date.parse(row.timestamp) === Date.parse(timestamp));
      const readServiceEvidence = async () =>
        (
          await readJson<ChartEvidence[]>(
            `/api/v1/evidence/chart?device_id=${encodeURIComponent(deviceId)}&limit=2000`,
          )
        ).filter((row) => row.monitor_id === serviceId);
      const hasExpectedReadings = (readings: string[]) =>
        readings.length === expectedReadings.length &&
        expectedReadings.every((reading, index) => readings[index] === reading);
      let retryPublishIndex = 0;
      await expect
        .poll(
          async () => {
            const readings = await readRecordedReadings();
            if (!hasExpectedReadings(readings) && retryPublishIndex < 5) {
              eventTimeCursor = Math.max(Date.now(), eventTimeCursor + 100);
              retryPublishIndex += 1;
              await publishCycle(
                activePublisher,
                topics,
                retryPublishIndex,
                eventTimeCursor,
              );
            }
            return readings;
          },
          { timeout: 120_000, intervals: [1_000, 2_000, 3_000] },
        )
        .toEqual(expectedReadings);
      await page.goto(`/?create=monitoring&target=${encodeURIComponent(fixtureTarget(deviceId))}`);

      await expect(
        page.getByRole("region", { name: "Monitoring workbench", exact: true }),
      ).toBeVisible();
      await page
        .getByRole("textbox", { name: "Monitor name", exact: true })
        .fill("Adaptive lifecycle monitor");
      await expect(page.getByText("L1", { exact: true }).first()).toBeVisible({
        timeout: 30_000,
      });
      await expect(page.getByText("L2", { exact: true }).first()).toBeVisible({
        timeout: 30_000,
      });
      await choosePipelineDetector(page);
      await page
        .getByRole("spinbutton", { name: "Max Leaf Samples", exact: true })
        .fill("8");
      await openPipelineSettings(page, "Service");
      await page
        .getByRole("spinbutton", {
          name: "Detector learning updates before calibration",
          exact: true,
        })
        .fill("20");
      await page
        .getByRole("spinbutton", { name: "Calibration observations", exact: true })
        .fill("8");
      await expectValidPipeline(page);

      const startResponsePromise = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname.endsWith("/v1/pipelines/apply") &&
          response.request().method() === "POST",
      );
      await page
        .getByRole("button", { name: "Start monitoring", exact: true })
        .click();
      const startResponse = await startResponsePromise;
      expect(startResponse.ok(), await startResponse.text()).toBeTruthy();
      const started = (await startResponse.json()) as { monitor_id: string };
      serviceId = started.monitor_id;

      const readServiceStatus = async () => {
        const services = await readJson<Array<{
          id: string;
          operational_status?: {
            stage?: string;
            message_count?: number;
          };
        }>>("/api/v1/monitors?active=true");
        return services.find((service) => service.id === serviceId)
          ?.operational_status;
      };
      const publishNextCycle = async (index: number) => {
        eventTimeCursor = Math.max(Date.now(), eventTimeCursor + 100);
        return publishCycle(activePublisher, topics, index, eventTimeCursor);
      };

      const publishedCycles: InputTimestamps[] = [];
      await expect
        .poll(async () => (await readServiceStatus())?.stage, {
          timeout: 240_000,
          intervals: [2_000, 5_000],
        })
        .toBe("waiting_for_data");

      for (let index = 0; index < 40; index += 1) {
        publishedCycles.push(await publishNextCycle(index));
      }
      await expect
        .poll(
          async () => {
            const status = await readServiceStatus();
            return {
              operational: status?.stage === "operational",
              allMessagesConsumed:
                (status?.message_count ?? 0) >= publishedCycles.length * 2,
            };
          },
          { timeout: 120_000, intervals: [5_000] },
        )
        .toEqual({
          operational: true,
          allMessagesConsumed: true,
        });

      let operationalEvidence: ChartEvidence[] = [];
      const lastPublishedCycle = publishedCycles[publishedCycles.length - 1];
      if (!lastPublishedCycle) {
        throw new Error("No telemetry cycles were published");
      }
      // The last cycle's L2 may wait for an L1 that is never published: L1 is
      // due again before L2 is, so alignment holds the refreshed pair back. The
      // last cycle counts as scored once its L1 is, with the held or new L2.
      try {
        await expect
          .poll(
            async () => {
              operationalEvidence = await readServiceEvidence();
              return operationalEvidence.some(
                (row) =>
                  row.strategy === "adaptive_stream" &&
                  Number.isFinite(row.anomaly_score) &&
                  Number.isFinite(row.threshold) &&
                  Date.parse(row.input_timestamps[l1Reading]!) ===
                    Date.parse(lastPublishedCycle.L1),
              );
            },
            { timeout: 120_000, intervals: [5_000] },
          )
          .toBe(true);
      } catch (error) {
        // Name what the monitor last reported, so a failure says whether the last
        // cycle was never scored or only scored with other input timestamps.
        console.log(
          JSON.stringify({
            expected: lastPublishedCycle,
            status: await readServiceStatus().catch(String),
            lastEvidence: operationalEvidence.slice(-4).map((row) => ({
              strategy: row.strategy,
              timestamp: row.timestamp,
              input_timestamps: row.input_timestamps,
            })),
            evidenceRows: operationalEvidence.length,
          }),
        );
        throw error;
      }

      // publishCycle sends L1 before L2. The monitor may score the intermediate
      // snapshot with the previous L2 as well as the fully refreshed pair.
      const expectedObservations = publishedCycles.flatMap((cycle, index) => {
        const previous = publishedCycles[index - 1];
        return previous ? [{ L1: cycle.L1, L2: previous.L2 }, cycle] : [cycle];
      });
      for (const row of operationalEvidence) {
        expect(Object.keys(row.input_timestamps).sort()).toEqual(expectedReadings);
        const normalizedInputs = {
          L1: new Date(row.input_timestamps[l1Reading]!).toISOString(),
          L2: new Date(row.input_timestamps[l2Reading]!).toISOString(),
        };
        expect(expectedObservations).toContainEqual(normalizedInputs);
        expect(Date.parse(row.timestamp)).toBe(
          Math.max(
            Date.parse(row.input_timestamps[l1Reading]!),
            Date.parse(row.input_timestamps[l2Reading]!),
          ),
        );
      }

      await page.goto(`/details/${deviceId}`);
      const l1Card = page
        .locator('[data-slot="card"]')
        .filter({ hasText: "L1" })
        .first();
      const l2Card = page
        .locator('[data-slot="card"]')
        .filter({ hasText: "L2" })
        .first();
      await expect(l1Card.getByText("Adaptive scores")).toBeVisible({
        timeout: 60_000,
      });
      await expect(l2Card.getByText("Adaptive scores")).toBeVisible({
        timeout: 60_000,
      });
      await zoomChart(page, l1Card);
      await expect(
        l1Card.getByRole("button", { name: "Return to live" }),
      ).toBeVisible();

      eventTimeCursor = Math.max(Date.now() + 1_000, eventTimeCursor + 100);
      const refreshedL1 = new Date(eventTimeCursor).toISOString();
      await publish(activePublisher, topics.L1, 123, refreshedL1);
      await expect
        .poll(() => hasTelemetryAt(l1Reading, refreshedL1), { timeout: 60_000 })
        .toBe(true);

      // L2's next value is overdue after opening and zooming the charts. The
      // monitor can score L1 with L2's held value, preserving its original time.
      let heldEvidence: ChartEvidence | undefined;
      await expect
        .poll(
          async () => {
            heldEvidence = (await readServiceEvidence()).find(
              (row) =>
                Date.parse(row.input_timestamps[l1Reading]!) === Date.parse(refreshedL1) &&
                Date.parse(row.input_timestamps[l2Reading]!) === Date.parse(lastPublishedCycle.L2),
            );
            return heldEvidence !== undefined;
          },
          { timeout: 120_000, intervals: [5_000] },
        )
        .toBe(true);
      expect(heldEvidence!.strategy).toBe("adaptive_stream");
      expect(Number.isFinite(heldEvidence!.anomaly_score)).toBe(true);
      expect(Number.isFinite(heldEvidence!.threshold)).toBe(true);
      expect(Date.parse(heldEvidence!.timestamp)).toBe(Date.parse(refreshedL1));

      const telemetryRefresh = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return (
          url.pathname.endsWith(measurementsPath(l1Reading)) &&
          url.searchParams.has("after_created")
        );
      });
      const heldEvidenceRefresh = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return (
          url.pathname.includes("/v1/evidence/chart") &&
          url.searchParams.has("after_created")
        );
      });
      await page.evaluate(() =>
        document.dispatchEvent(new Event("visibilitychange")),
      );
      await Promise.all([telemetryRefresh, heldEvidenceRefresh]);
      await expect(l1Card.getByText("1 awaiting score")).toBeHidden();
      await expect(
        l1Card.getByRole("button", { name: "Return to live" }),
      ).toBeVisible();

      const refreshedL2 = new Date(Date.parse(refreshedL1) + 75).toISOString();
      await publish(activePublisher, topics.L2, 456, refreshedL2);
      let delayedEvidence: ChartEvidence | undefined;
      await expect
        .poll(
          async () => {
            delayedEvidence = (await readServiceEvidence()).find(
              (row) =>
                Date.parse(row.input_timestamps[l1Reading]!) === Date.parse(refreshedL1) &&
                Date.parse(row.input_timestamps[l2Reading]!) === Date.parse(refreshedL2),
            );
            return delayedEvidence !== undefined;
          },
          { timeout: 120_000, intervals: [5_000] },
        )
        .toBe(true);
      expect(Date.parse(delayedEvidence!.timestamp)).toBe(
        Date.parse(refreshedL2),
      );
      expect(Number.isFinite(delayedEvidence!.anomaly_score)).toBe(true);
      expect(Number.isFinite(delayedEvidence!.threshold)).toBe(true);

      await expect
        .poll(() => hasTelemetryAt(l2Reading, refreshedL2), { timeout: 120_000 })
        .toBe(true);

      const evidenceRefresh = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return (
          url.pathname.includes("/v1/evidence/chart") &&
          url.searchParams.has("after_created")
        );
      });
      const l2TelemetryRefresh = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return (
          url.pathname.endsWith(measurementsPath(l2Reading)) &&
          url.searchParams.has("after_created")
        );
      });
      await page.evaluate(() =>
        document.dispatchEvent(new Event("visibilitychange")),
      );
      await Promise.all([evidenceRefresh, l2TelemetryRefresh]);
      await expect(l1Card.getByText("1 awaiting score")).toBeHidden();
      await expect(
        l1Card.getByRole("button", { name: "Return to live" }),
      ).toBeVisible();
      // The chart summary, not the alarm table under it, names the score against its threshold.
      const scoreLabel = /^Anomaly score: now .+× threshold \(score .+, threshold .+\)$/u;
      await expect(l1Card.getByText(scoreLabel)).toBeVisible({
        timeout: 30_000,
      });
      await l2Card.scrollIntoViewIfNeeded();
      await expect(l2Card.getByTestId("telemetry-echart")).toBeVisible({
        timeout: 30_000,
      });
      await expect(l2Card.getByText(scoreLabel)).toBeVisible({
        timeout: 30_000,
      });
    } finally {
      if (publisher) await publisher.endAsync();
      if (serviceId && authToken) {
        await api.delete(`/api/v1/monitors/${encodeURIComponent(serviceId)}`, {
          failOnStatusCode: false,
          headers: { Authorization: `Bearer ${authToken}` },
        });
      }
      if (authToken) await removeTestCharger(api, authToken, deviceId);
      await api.dispose();
    }
  });
});
