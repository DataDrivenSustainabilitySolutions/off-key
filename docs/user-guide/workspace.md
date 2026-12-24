# Workspace

The web app shares one persistent sidebar across four workspaces, agent chats, pinned shortcuts and account settings.

## Layout

| Area | Contents |
| --- | --- |
| **New chat** | Starts a conversation with an agent that inspects your telemetry, writes or composes detection graphs, replays them on history and prepares monitors (shown to roles with **Manage monitors**; see [Chat with an agent](agents.md#chat-with-an-agent)). |
| **Monitoring** | Fleet-wide monitors, their operational phase, recent anomaly counts and detail views. |
| **Sources** | The catalogue of MQTT brokers, HTTP APIs and push endpoints, with connection checks, auto-discovery, live previews, recording policies and the tree of devices, topics and readings. |
| **Reporting** | Fleet-wide alarms grouped by day, with filters by source, reading, time range and p-value. |
| **Designs** | The visual [Composer](composer.md) (**Graphs**) and offline benchmark datasets (**Datasets**; shown to roles with **Use Designs** or **Manage monitors**). |
| **Chats** | Up to eight recent conversations with live status indicators (**Waiting**, **Working**, **Stopped**). |
| **Pinned** | Readings, devices and monitors you starred. Pinned items sync with your account across browsers. |
| **Settings** & account | Anchored at the bottom of the sidebar. |

Drag the sidebar's right border to resize it (double-click to reset), or collapse it for full-width charts and graphs. On narrow screens the sidebar opens as a modal drawer.

## Inspecting a source

Select any broker, device, topic or reading on **Sources**—or click a pinned reading or device in the sidebar—to open its detail view. Numeric and boolean readings display an interactive history chart above three tabs:

| Tab | Contents |
| --- | --- |
| **Monitoring** | Active monitors watching the source's readings, plus **Create monitor** pre-bound to it. |
| **Recording** | Recording policy controls, push ingest tokens (for push sources), or child reading summaries. |
| **Anomalies** | Recent alarms involving the source's readings, with a direct filter link into **Reporting**. |

The selected node and active tab are encoded in the URL (`/sources?source=…&tab=…`), so bookmarks, reloads and browser history preserve your place. Clicking **Sources** above the title returns to the full catalogue tree with your search query, expanded branches and scroll position intact. Expanding or collapsing a tree branch with its chevron never changes the active selection.

## Navigating the catalogue

Sources contain devices (which may nest), topic or request-path segments, and leaf readings. Single-child MQTT topic chains fold into one compact row while preserving the full path on hover.

Use the toolbar beside the search box to filter to a shared **Collection** (folder icon), show **Only readings with data** (filter icon), or **Collapse all** branches.

| Shortcut | Action |
| --- | --- |
| ++ctrl+k++ / ++cmd+k++ | Open **Sources** and focus catalogue search from anywhere in the app. |
| ++escape++ (in search) | Clear the search query and restore the tree position. |
| ++arrow-up++ / ++arrow-down++ | Move across visible rows. |
| ++arrow-right++ / ++arrow-left++ | Expand or collapse a branch. |
| ++enter++ | Open the highlighted row. |

Search matches display names, stable identifiers, units, payload pointers and full topic or metric paths across both open and collapsed branches.

## Activity indicators

Every reading displays a status dot indicating arrival freshness and health, plus an outer ring whenever at least one active monitor watches it:

| Indicator | State | Meaning |
| --- | --- | --- |
| Filled teal | Receiving | Fresh values arrived recently over active recording or a live preview. |
| Hollow teal | Waiting | Recording or a live preview is active, but no recent value has arrived. |
| Hollow grey | Not recorded | Recording is off and no live preview is open. |
| Red | Anomaly | A watching monitor raised at least one alarm on this reading in the last 24 hours. |
| Amber | Attention | A running monitor watches this reading while data is stale, or the source connection is unreachable or reconnecting. |

A badge beside a row counts alarms raised in the last 24 hours. Devices, topics, brokers and collections sum the counts of their child readings so alarms remain visible even when branches are collapsed.

## Account and permissions

| Aspect | Behavior |
| --- | --- |
| **Joining** | Members join via an invitation link sent by an administrator or member manager and choose a password of at least 12 characters. |
| **Sessions** | Standard sign-ins last 12 hours or until the browser closes; **Remember this device** keeps the session active for 30 days with daily token rotation. |
| **Deep links** | Opening a protected URL while signed out returns you to that exact page and query state after signing in. |
| **Roles** | Every active member can read the shared workspace (Dojo dataset reads require **Use Designs**). Roles grant write permissions; actions outside your role stay hidden. |
| **Agents** | Automated clients authenticate with `offkey_` bearer keys rather than passwords. See [Agents](agents.md). |

| Permission | Grants access to |
| --- | --- |
| **Manage sources** | Catalogue structure, auto-discovery, source credentials, push tokens, recording policies and live previews. |
| **Manage monitors** | Graph composer saves, component builds and reviews, monitor creation/stopping and agent chats. |
| **Manage alarms** | Manual alarm creation and single or bulk alarm deletion. |
| **Use Designs** | Creating, importing, exporting and labelling frozen datasets in **Designs**. |
| **Manage members** | Member invitations, account status, custom roles, agent keys and component promotion policies. |

**Administrator** permanently holds all permissions. See [Single organization](../single-organization.md) for full security and membership rules.

## Settings

Open **Settings** from your account menu at the bottom of the sidebar. Settings open in an overlay (`?settings=…`) without interrupting the page underneath.

| Section | Contents |
| --- | --- |
| **Account** | Your current role and permissions, plus **Members**, **Roles** and **Agents** for member managers. |
| **Appearance** | **Light**, **Dark** or **Follow system** (stored per browser). |
| **Catalogue** | Full-catalogue JSON import and export, plus encrypted **Source credentials** for source managers. |
| **System status** | Live collector health diagnosis, database storage usage, storage cap and retention windows. |

## Application routes

| Route | Purpose |
| --- | --- |
| `/` | Monitoring list, or a single monitor detail view (`/?service=<id>`). |
| `/sources` | Source catalogue overview and per-source inspection (`/sources?source=<key>`). |
| `/anomalies`, `/anomalies/:alarmId` | Fleet-wide **Reporting** list and single-alarm investigation view. |
| `/designs` | Graph **Composer** (`/designs`) and Dojo **Datasets** (`/designs?view=datasets`). |
| `/chat`, `/chat/:conversationId` | Agent conversations. |
| `/details/:deviceId`, `/details/broker/:brokerId` | Multi-chart telemetry view for one device or a broker's unassigned readings. |
| `/login`, `/register`, `/forgot-password`, `/reset-password` | Authentication, invitation acceptance and password recovery. |

## Troubleshooting

| Message | Likely cause | Action |
| --- | --- | --- |
| Login failed or session expired | Invalid credentials or revoked/expired session | Sign in again or request a password reset link. |
| No brokers configured yet | Empty catalogue | Add a source on [Sources](sources.md) or import a catalogue under **Settings → Catalogue**. |
| Telemetry request failed | Backend API or database is unreachable | Check **Settings → System status**, then inspect `core` and `timescaledb` health. |
| Monitor start refused | Bound reading is not a recorded number, is claimed by another live monitor, or uses an unapproved component | Enable numeric recording in [Sources](sources.md), check active live monitors, or review component stages in [Composer](composer.md). |
