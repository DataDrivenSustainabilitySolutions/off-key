// @vitest-environment node
import { expect, it, vi } from "vitest";
import { publishPipelineSamples } from "../../e2e/helpers/pipelineSamples";


it("publishes coherent real-time frames separated by at least 100ms, even across batches and immediate acknowledgements", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const messages: Array<{
    topic: string;
    value: number;
    sentAt: number;
    qos: number;
  }> = [];
  const client = {
    publishAsync: vi.fn(
      async (topic: string, body: string, options: { qos: 1 }) => {
        const value = JSON.parse(body) as number;
        messages.push({
          topic,
          value,
          sentAt: Date.now(),
          qos: options.qos,
        });
      },
    ),
  };
  const topics = {
    voltage: "voltage",
    current: "current",
    temperature: "temperature",
  };
  const first = publishPipelineSamples(client, topics, 2);
  await vi.advanceTimersByTimeAsync(200);
  await first;
  const second = publishPipelineSamples(client, topics, 1);
  await vi.advanceTimersByTimeAsync(100);
  await second;

  expect(messages).toHaveLength(9);
  const frameTimes: number[] = [];
  for (let offset = 0; offset < messages.length; offset += 3) {
    const frame = messages.slice(offset, offset + 3);
    const sentAt = frame[0]!.sentAt;
    expect(frame.map((message) => message.topic)).toEqual(
      Object.values(topics),
    );
    expect(new Set(frame.map((message) => message.sentAt)).size).toBe(1);
    for (const message of frame) {
      expect(typeof message.value).toBe("number");
      expect(Number.isFinite(message.value)).toBe(true);
      expect(message.qos).toBe(1);
    }
    if (frameTimes.length)
      expect(sentAt - frameTimes[frameTimes.length - 1]!).toBeGreaterThanOrEqual(100);
    frameTimes.push(sentAt);
  }
  expect(new Set(frameTimes).size).toBe(3);
});
