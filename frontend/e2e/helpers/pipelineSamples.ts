type Publisher = {
  publishAsync(
    topic: string,
    message: string,
    options: { qos: 1 },
  ): Promise<unknown>;
};

/** Publish coherent plain scalar frames through the external source broker. */
export async function publishPipelineSamples(
  client: Publisher,
  topics: Record<string, string>,
  count: number,
) {
  for (let index = 0; index < count; index++) {
    for (const [at, name] of ["voltage", "current", "temperature"].entries()) {
      const value =
        name === "temperature"
          ? 20 + index / 100
          : (at + 1) * 10 + Math.sin(index / (at + 2));
      await client.publishAsync(topics[name]!, JSON.stringify(value), {
        qos: 1,
      });
    }
    // QoS acknowledgements can finish inside one millisecond on the CI broker.
    // The next frame must represent a later real observation, including the next call.
    await new Promise<void>((resolve) => setTimeout(resolve, 100));
  }
}
