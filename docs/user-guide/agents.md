# Agents

An agent is a program that works through the API in place of a person, such as an assistant that designs monitors. It signs in with a key and finds what it may do as MCP tools.

## Create a key

**Settings → Account → Agents** creates a key under a name. It needs the permission to manage members.

- The key is shown once. Only a digest is stored, so a lost key is replaced, not recovered.
- **Revoke** stops a key with its next request. Monitors it started keep running.

## What a key may do

Every key can read what a member reads, check and edit a design, test it on history in the Dojo, and propose it. What a key may start is set per key.

| Key | Starts | Then |
| --- | --- | --- |
| **Proposes only** | Nothing. | A member reviews the [proposal](composer.md#proposals) and starts it. |
| **Starts in shadow** | Monitors that record the alarms they would raise and raise none. | A member takes them live. |
| **Starts live** | Monitors that raise alarms. | |

| A key cannot | |
| --- | --- |
| Stop, replace or delete monitors | Except a shadow monitor its own key started, with a note. |
| Change sources, labels, members, roles or keys | |
| Use an operation added later | New operations are closed to keys until they are opened on purpose. |

Creating a key, changing what it may do, revoking it and every monitor a key starts are logged as security events.

## Connect over MCP

An agent that speaks the Model Context Protocol needs the address, which stands beside a new key, and the key as a bearer token.

```json
{
  "mcpServers": {
    "aberration": {
      "type": "http",
      "url": "https://<dashboard>/api/v1/mcp",
      "headers": { "Authorization": "Bearer offkey_…" }
    }
  }
}
```

The tools are listed under [MCP server for agents](../reference/backend-api.md#mcp-server-for-agents). The same key works on the HTTP API under `/v1`.

## What agents leave behind

| Trace | Where |
| --- | --- |
| Proposals | **Proposals** on the Monitoring page, with the reason, evidence and limits the agent gave. |
| Tests | Runs, studies and experiments in the [Dojo](dojo.md). |
| Blocks | Scoring blocks in **Add step**, each with the study that tested it. |
| Investigations | The record of how a question was answered, for a member to review. |
