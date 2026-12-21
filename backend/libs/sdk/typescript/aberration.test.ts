import assert from "node:assert/strict";
import test from "node:test";

import { ApiError, Client, type GraphReplayCreate } from "./aberration.ts";

interface RecordedRequest {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: BodyInit | null | undefined;
}

function makeClient(responses: Response[]) {
  const sent: RecordedRequest[] = [];
  const fakeFetch: typeof fetch = async (input, init) => {
    sent.push({
      url: String(input),
      method: init?.method ?? "GET",
      headers: (init?.headers ?? {}) as Record<string, string>,
      body: init?.body,
    });
    const next = responses.shift();
    if (!next) throw new Error("Unexpected fetch call");
    return next;
  };
  return {
    client: new Client({ url: "https://example.test/api///", key: "offkey_test", fetch: fakeFetch }),
    sent,
  };
}

test("sends bearer auth, encodes path segments, serializes queries and JSON bodies", async () => {
  const { client, sent } = makeClient([
    new Response(JSON.stringify({ ticks: 50, passed: true, fired_count: 1 }), {
      status: 200,
      headers: { "content-type": "application/json" },
    }),
    new Response("a,b\n1,2\n", {
      status: 200,
      headers: { "content-type": "text/csv" },
    }),
    new Response(null, { status: 204 }),
  ]);

  // Shared request/response models must keep defaulted fields optional so callers
  // can construct minimal payloads without filling in every server default.
  const request: GraphReplayCreate = {
    graph: { format: "aberration.graph/1", title: "Smoke", inputs: [], nodes: [] },
    bindings: { value: ["s1"] },
  };

  const replayed = await client.replay_component_graph(request);
  assert.equal(replayed.passed, true);

  const exported = await client.export_dojo_dataset_csv("ds/1", { include_labels: true });
  assert.equal(exported, "a,b\n1,2\n");

  const deleted = await client.delete_dojo_dataset("ds 1");
  assert.equal(deleted, undefined);

  assert.equal(sent[0]?.url, "https://example.test/api/v1/components/replay-graph");
  assert.equal(sent[0]?.headers.Authorization, "Bearer offkey_test");
  assert.equal(sent[0]?.headers["Content-Type"], "application/json");
  assert.equal(sent[1]?.url, "https://example.test/api/v1/dojo/datasets/ds%2F1/csv?include_labels=true");
  assert.equal(sent[2]?.url, "https://example.test/api/v1/dojo/datasets/ds%201");
});

test("sends CSV bodies verbatim with text/csv content type", async () => {
  const { client, sent } = makeClient([
    new Response(JSON.stringify({ id: "d-csv" }), {
      status: 201,
      headers: { "content-type": "application/json" },
    }),
  ]);

  const dataset = await client.import_dojo_csv("timestamp,value\n2026-01-01T00:00:00Z,1\n", {
    name: "Uploaded",
  });
  assert.equal(dataset.id, "d-csv");
  assert.equal(sent[0]?.headers["Content-Type"], "text/csv");
  assert.equal(sent[0]?.body, "timestamp,value\n2026-01-01T00:00:00Z,1\n");
});

test("throws ApiError with name and detail for JSON, empty, and malformed error bodies", async () => {
  const { client } = makeClient([
    new Response(JSON.stringify({ detail: "not allowed" }), {
      status: 403,
      headers: { "content-type": "application/json" },
    }),
    new Response("<html>bad gateway</html>", {
      status: 502,
      headers: { "content-type": "application/json" },
    }),
    new Response("", {
      status: 503,
      headers: { "content-type": "application/json" },
    }),
  ]);

  await assert.rejects(
    () => client.list_members(),
    (error: unknown) => {
      if (!(error instanceof ApiError)) return false;
      assert.equal(error.name, "ApiError");
      assert.equal(error.status, 403);
      assert.equal(error.detail, "not allowed");
      assert.equal(error.operation, "GET /v1/members");
      return true;
    },
  );

  await assert.rejects(
    () => client.get_agent(),
    (error: unknown) => {
      if (!(error instanceof ApiError)) return false;
      assert.equal(error.status, 502);
      assert.equal(error.detail, "<html>bad gateway</html>");
      return true;
    },
  );

  await assert.rejects(
    () => client.get_agent(),
    (error: unknown) => {
      if (!(error instanceof ApiError)) return false;
      assert.equal(error.status, 503);
      assert.equal(error.detail, undefined);
      return true;
    },
  );
});
