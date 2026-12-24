# Agents

An agent is a program—such as the built-in server assistant, an external coding agent over MCP, or an automation script using the SDK—that inspects telemetry, builds and replays WebAssembly detection graphs, answers member questions and manages monitors through the API.

## Create an agent key

Under **Settings → Account → Agents** (requires **Manage members**), create a named key and choose its monitor-start permission:

- The secret (`offkey_…`) is displayed **once** upon creation. Only a cryptographic digest is stored, so lost keys are revoked and replaced rather than recovered.
- Clicking **Revoke** invalidates the key immediately on its next request while leaving any monitors it already started running.

## Permissions and guardrails

Agent keys hold no member role. Every key can inspect catalogue devices, readings, statistical profiles, measurements, monitors, evidence, alarms, component library items, saved graphs and Dojo datasets (except [hidden holdout labels](dojo.md#holdout-labels-for-agent-evaluation)); write, compile and replay components and multi-node graphs; propose dataset labels; request component reviews; and reply to chats assigned to it.

Monitor startup rights are configured per key and can be updated at any time:

| Grant | API value | Permitted monitor actions |
| --- | --- | --- |
| **Proposes only** | `nothing` | Cannot start or stop monitors. Shares tested graphs in Chat or saves them to **Saved graphs** for a member to review and start. |
| **Starts in shadow** | `shadow` | May start **shadow** monitors (`shadow: true`) and stop shadow monitors started by the same key (with a mandatory explanation note). |
| **Starts live** | `live` | May start **shadow** or **live** monitors (subject to component `live` review gates and exclusive reading claims), and may stop shadow monitors started by the same key. |

| Hard boundaries enforced on every agent key |
| --- |
| Cannot stop, rename, replace or delete **live** monitors, or stop shadow monitors started by another key or member. |
| Cannot approve or decline component promotion reviews, delete saved graphs, or alter promotion policy rules. |
| Cannot modify sources, credentials, push tokens, recording policies, confirmed dataset labels, alarms, members, roles or agent keys. |
| Cannot read labels or label-scored metrics on datasets where a member enabled **Hide labels from agents**. |
| Cannot call newly added API endpoints unless those endpoints are explicitly marked open to agent keys. |

Key creation, permission changes, revocations and agent-initiated monitor starts and stops are recorded in audit and monitor history.

## Chat with an agent

Click **New chat** in the sidebar (`/chat`, requires **Manage monitors**)—or click **Ask about this** / **Ask in chat** on any source, monitor, dataset, saved graph or device page—to collaborate with an agent directly in the web app.

### Referencing workspace items with `@`

Type `@` in the message box to attach live context from anywhere in the installation (filterable with prefixes such as `@reading:`, `@monitor:`, `@dataset:`, `@component:`, `@graph:`, `@device:`, `@group:`, `@broker:` or `@health` for an overall system health snapshot). Attached items travel as structured references so the agent inspects the exact entities you mean without ambiguity.

### Choosing who answers

Use the responder selector beneath the message box (**Answered by …**) to pick between two execution modes (switchable mid-conversation):

- **Assistant (on the server):** runs directly inside `core` using the operator's `ANTHROPIC_API_KEY` and `ASSISTANT_MODEL`. It inspects data, writes and compiles Rust components, replays graphs and presents tested monitor cards in chat, acting with propose-only safety so you choose whether to launch in shadow or live. (Disabled automatically when `ANTHROPIC_API_KEY` is unset.)
- **Your own agent (over MCP):** routes the conversation to any organization agent key you select—for example Claude Code or Codex running on your workstation. Your external agent polls or checks `list_conversations`, reads structured messages via `read_conversation` and posts rich replies via `reply_to_conversation`.

Consumer chat subscriptions (Claude.ai or ChatGPT web logins) cannot be used directly by third-party servers; connect a local CLI agent such as Claude Code or Codex via an MCP key instead, or configure `ANTHROPIC_API_KEY` on the server.

### Interactive cards in replies

Agent replies can embed rich, actionable artifacts alongside plain text:

- **Steps:** a collapsible trace of every tool call the agent executed.
- **Component cards:** newly written Rust components with build logs, port definitions, expandable `src/lib.rs` source and inline **Request / Approve review** controls.
- **Replay cards:** input/output envelope plots, firing timestamps and reasons, and per-tick WebAssembly instruction fuel charts.
- **Graph cards:** an inline SVG preview of a complete `aberration.graph/1` pipeline with component approval status and replay metrics (ticks, firings/day, precision, recall and median detection delay). Click **Inspect** or **Start monitor** to open a full-screen graph inspector where you can approve waiting components and start the monitor in shadow or live mode without leaving the chat, or **Edit in Designs** to open it in the [Composer](composer.md).
- **Choices:** structured multiple-choice prompts you can answer with a single click.

Each member sees only their own conversations; an external agent key sees only conversations assigned to it. Deleting a conversation leaves any components, saved graphs or monitors created during it intact.

## Connect over MCP

External MCP clients connect over stateless streamable HTTP using an agent key as a bearer token:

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

In a typical autonomous workflow, an MCP agent:

1. Calls `get_access` and `get_system_health` (or `list_devices`, `list_readings`, `profile_reading` and `get_values`) to understand cadence, seasonality, noise and capacity.
2. Calls `read_library` (including `host_models=true`, and `download_host_model` if weights are uncached) to inspect built-in WebAssembly and remote inference components.
3. Optionally reads `get_component_template`, calls `write_component` to compile custom Rust detection logic in the server sandbox in ~1 second, and runs `replay_component` to promote the draft to `tested`.
4. Assembles an `aberration.graph/1` pipeline and calls `replay_graph`—optionally passing synthetic `faults` to evaluate precision, recall, detection delay and per-sensor `attributions` on recorded history.
5. Saves the graph (`save_graph`), requests promotion review (`request_component_review`), replies in Chat (`reply_to_conversation`), or starts a shadow/live monitor (`start_component_graph_monitor`).

Every MCP tool and its underlying REST route are listed under [MCP server for agents](../reference/backend-api.md#mcp-server-for-agents).

## Script it with the SDK

Agents and engineers with code execution can run multi-step evaluations in a single Python or TypeScript script—looping across readings, sweeping component parameters or comparing candidate graphs—so only concise summary tables return to the model context.

Install the Python SDK (Python 3.12+, `httpx`):

```bash
pip install "aberration-sdk @ git+https://github.com/aberrated-systems/aberration#subdirectory=backend/libs/sdk"
export ABERRATION_URL=https://<dashboard>/api ABERRATION_KEY=offkey_…
```

```python
from aberration import Client

with Client() as client:
    profile = client.profile_reading("stream:dc-current", days=14)
    replay = client.replay_graph(
        graph,
        bindings={"current": ["stream:dc-current"]},
        days=7,
    )
    print(replay["ticks"], replay["fired_count"], replay.get("label_evaluation"))
```

- **Full OpenAPI coverage:** every `/v1` operation (except raw `/v1/ingest` pushes) is a typed method on `Client` matching its OpenAPI `operationId`—such as `list_devices`, `profile_reading`, `list_components`, `create_component`, `build_component`, `replay_component`, `replay_component_graph`, `create_component_graph_monitor` and `query_alarms`. Return payloads are typed as `TypedDict` definitions in `aberration.api`, and HTTP errors raise `ApiError` with the server's message in `detail`.
- **Multi-call helpers:** `client.measurements(reading_id, start, end)` fetches all raw points across paginated cursors in chronological order; `client.replay_graph(graph, bindings, days=7, dataset_id=...)` wraps multi-node graph replay; and `client.wait_until(read, done, timeout=600)` polls asynchronous state cleanly.
- **Worked example:** [`compare_starters.py`](https://github.com/aberrated-systems/aberration/blob/main/backend/libs/sdk/examples/compare_starters.py) profiles a reading and benchmarks every built univariate library component over the same recorded week.
- **Zero-dependency TypeScript client:** [`aberration.ts`](https://github.com/aberrated-systems/aberration/blob/main/backend/libs/sdk/typescript/aberration.ts) provides the exact same generated methods and types in a single standalone file runnable directly on Node 22.6+ (`new Client({ url, key })`).

Both clients are generated directly from the gateway's OpenAPI schema and verified in CI on every API change.
