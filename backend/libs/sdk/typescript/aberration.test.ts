import assert from "node:assert/strict";
import test from "node:test";

import { ApiError, Client, type PipelineDefinition } from "./aberration.ts";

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
    new Response(JSON.stringify({ id: "run-1", status: "queued" }), {
      status: 201,
      headers: { "content-type": "application/json" },
    }),
    new Response("a,b\n1,2\n", {
      status: 200,
      headers: { "content-type": "text/csv" },
    }),
    new Response(null, { status: 204 }),
  ]);

  // Shared request/response models must keep defaulted fields optional so callers
  // can construct minimal designs without filling in every server default.
  const definition: PipelineDefinition = {
    input_slots: [{ id: "value", label: "Power" }],
    nodes: [{ id: "src", kind: "source", component: "source.stream" }],
    edges: [{ source: "src", target: "out" }],
  };

  const run = await client.create_dojo_run({
    dataset_id: "d1",
    name: "Smoke",
    definition,
    bindings: { value: "s1" },
  });
  assert.equal(run.id, "run-1");

  const exported = await client.export_dojo_experiment("exp/1", { format: "csv" });
  assert.equal(exported, "a,b\n1,2\n");

  const deleted = await client.delete_dojo_dataset("ds 1");
  assert.equal(deleted, undefined);

  assert.equal(sent[0]?.url, "https://example.test/api/v1/dojo/runs");
  assert.equal(sent[0]?.headers.Authorization, "Bearer offkey_test");
  assert.equal(sent[0]?.headers["Content-Type"], "application/json");
  assert.equal(sent[1]?.url, "https://example.test/api/v1/dojo/experiments/exp%2F1/export?format=csv");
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
