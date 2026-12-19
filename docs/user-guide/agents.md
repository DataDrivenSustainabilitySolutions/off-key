# Agents

An agent is a program that works through the API in place of a person, such as an assistant that designs monitors. It signs in with a key and finds what it may do as MCP tools, or scripts the API with a typed client.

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
| Read labels on holdout datasets | When a member hides labels on a dataset, keys see its values and diagnostics without its labels or label-scored metrics. |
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

## Chat with an agent

**New chat** in the sidebar opens a chat with an agent that reads the same
sources, readings, alarms and monitors you see. Ask how a reading behaved, what
happened today that raised no alarm, or say what you want watched: the agent
then designs a monitor, tests it on recorded history and hands it to you to
start. **Ask about this** on a source in Sources opens a chat about its
readings. A member who may manage monitors can chat, and one of two agents
answers. The button under the message box chooses which:

- **The assistant** runs on the server with the operator's Anthropic API key
  (`ANTHROPIC_API_KEY`). Without a key it is not offered, and the conversation
  says so. It may read, design, test and propose, like a key that proposes
  only; the member starts what it proposes, in shadow or live.
- **An agent of your own**, such as Claude Code on your computer, connected with
  a key over MCP. It finds the conversations that name its key with
  `list_conversations`, reads the newest messages with `read_conversation` and
  answers with `reply_to_conversation`.

A reply can carry more than text: the steps the agent took to answer, readings
to look at, a design to see on the canvas beside the chat, a test with its
alarms, a proposal to start, and a question with answers to tap. **Review and start** on a proposal opens it in
the setup, where you start it in shadow or live. A member sees only their own chats, and a key only those
that name it. Deleting a chat keeps the designs, tests and proposals it
led to.

Signing in with a ChatGPT or Claude subscription is not offered: neither lets
another app use a subscription for its own calls. Use an API key on the server,
or connect your own agent.

## Script it with the SDK

An agent that can run code can write one script for work of many steps, such as testing three designs on the same week and keeping the best. Only what the script prints comes back to the agent, not every series it read. The same key works, and so do the same limits: the API decides what a key may do.

The Python client needs Python 3.12 and `httpx`:

```bash
pip install "aberration-sdk @ git+https://github.com/DataDrivenSustainabilitySolutions/off-key#subdirectory=backend/libs/sdk"
export ABERRATION_URL=https://<dashboard>/api ABERRATION_KEY=offkey_…
```

```python
from aberration import Client

with Client() as client:
    run = client.test_design(design, {"value": "stream:dc-current"}, days=7)
    run = client.wait_for_run(run["id"])
    print(client.get_dojo_run_report(run["id"])["metrics"]["false_alarms_per_day"])
```

- Every operation of the API is a method named after it in the [OpenAPI schema](../reference/backend-api.md), such as `list_devices`, `profile_reading`, `edit_unsaved_design`, `create_dojo_run` or `list_alarms`. Its docstring says whether a key may call it.
- Answers are the API's JSON, typed as `TypedDict`s in `aberration.api`, so an editor or type checker knows every field. A refusal raises `ApiError` with the API's words in `detail`.
- Work of several calls has a helper: `measurements` reads every value of a reading in a time window, `test_design` replays a design in the Dojo as the MCP tool does, and `wait_for_run`, `wait_for_experiment` and `wait_for_start` wait for what runs.
- [`compare_starters.py`](https://github.com/DataDrivenSustainabilitySolutions/off-key/blob/main/backend/libs/sdk/examples/compare_starters.py) tests every starter design on the same week of one reading and prints a table.

A TypeScript client with the same API methods is a single file without dependencies, [`aberration.ts`](https://github.com/DataDrivenSustainabilitySolutions/off-key/blob/main/backend/libs/sdk/typescript/aberration.ts). Node 22.6 or newer runs it as it is: `new Client({ url, key })`.

Both clients are generated from the API's schema and change with it.

## What agents leave behind

| Trace | Where |
| --- | --- |
| Proposals | **Proposals** on the Monitoring page, with the reason, evidence and limits the agent gave. |
| Tests | Runs and experiments in [Designs](dojo.md). |
| Blocks | Scoring blocks in **Add step**, each with the run that tested it. |
| Investigations | The record of how a question was answered, for a member to review. |
