# Monitoring workspace

Frontend architecture of the signed-in web application: layout shell, virtualized source catalogue, workspace views and telemetry chart caching.

All authenticated pages share a single lazy-loaded shell (`ApplicationWorkspace`) following the enforced downward import hierarchy `app → pages → features/* → domain → shared` (`frontend/eslint-layers.js`).

## Shell and global navigation

- **`AppSidebar` (`frontend/src/app/`):** renders **New chat** (`/chat`, when the member holds `manage_monitors`), `WorkspaceNavigation` (**Monitoring** `/`, **Sources** `/sources`, **Reporting** `/anomalies`, and **Designs** `/designs` when `isGuest || can("use_dojo") || can("manage_monitors")`), recent **Chats** (up to eight conversations with live state badges), collapsible **Pinned** shortcuts (`SavedNavigation`), and `SidebarFooter` (account menu and **Settings**).
- **Responsive drawer & resize:** on desktop, the sidebar's right border resizes smoothly between `240px` and `480px` (leaving at least `480px` for content; double-click resets to `288px`) and persists per account in local storage (`aberration:explorer:v1:<account>`). On narrow viewports, the same navigation renders inside an accessible Radix modal drawer.
- **`SettingsOverlay` (`?settings=account | preferences | catalogue | status`):** mounts over the active page without unmounting underlying charts or composer state. Legacy routes (`/account`, `/system/status`, `/account/settings`) redirect into the query-parameter overlay, and `/entities` redirects to `/sources`.

## Catalogue tree and selection state

`CatalogueProvider` (`features/workspace/`) holds the revisioned `/v1/catalogue` document, live preview session, account-scoped tree state (expanded keys, active collection filter, `reportedOnly` toggle, scroll offsets) and bounded history cache across route transitions.

- **Flattening and virtualization:** `catalogue-tree.ts` flattens visible brokers, devices, topic/path segments and readings from expanded keys so collapsed branches allocate nothing, and `ExplorerList` virtualizes rows with TanStack Virtual. Single-child MQTT topic chains fold into one row while preserving full ancestry; multiple JSON Pointer fields on one topic render as distinct reading leaves.
- **Keyboard and URL contract:** `ExplorerList` uses a single roving `tabIndex` (`ArrowUp`/`ArrowDown`/`Home`/`End` to move, `ArrowRight`/`ArrowLeft` to expand or collapse without changing selection, `Enter` to select). `Cmd/Ctrl+K` from anywhere outside modal dialogs navigates to `/sources` and focuses search (`Escape` clears search and restores scroll position). Selected nodes synchronize with `/sources?source=<nodeKey>&tab=<monitoring|recording|anomalies>`.
- **Activity and monitoring indicators (`SourceDot`):** status circles derive tone from live collection/preview freshness and 24-hour alarm counts (`live` teal, `anomaly` red, `problem` amber, `off` grey; filled while actively receiving, hollow when waiting or off) and render an outer ring (`data-monitored`) when watched by an active monitor.
- **Recording & discovery (`features/catalogue/`):** `SourceRecordingInspector` edits inherited or explicit policies (`Same as above`, `Off`, `Every message`, `At intervals`) with dirty-draft navigation guards and affected-monitor confirmation. `SourceDiscoveryDialog` runs bounded MQTT/HTTP discovery (`POST /v1/sources/discover`), `PushTokensSection` manages `offkey_ingest_*` tokens on `push` sources, and `SourceCredentialsSection` manages envelope-encrypted logins under **Settings → Catalogue**.

## Workspace views

### Monitoring (`/` and `/?service=<id>`)

- **`MonitoringServiceList`:** polls `/v1/monitors/overview` (every 20 s on the list, every 5 s while inspecting a monitor), sorting `Attention` monitors first, then `Pinned`, then alphabetical. Filter tabs expose `All`, `Watching`, `Preparing`, `Stopped`, and conditional `Attention`, `Pinned` and `Ended` (`Ended` monitors appear exclusively under the `Ended` tab). Clicking **Create** navigates to `/designs`.
- **`MonitoringServiceDetail`:** inline-editable display name (`PATCH /v1/monitors/{id}`), actions menu (`Copy monitor ID`, `Ask in chat`, `Open in composer` → `/designs?monitor=<id>`, `Stop and remove monitor`, `Erase its data`), collapsible `RationaleCard` (author chip, 4 rationale fields and `Starts and stops` timeline), `ShadowReview` (`Take live` → `/designs?monitor=<id>&live=1` and `Stop`), and `Overview`, `Evidence` and `Configuration` tabs.

### Designs (`/designs`)

`DojoWorkspace` (`features/dojo/`) hosts two top-level views:

- **`Graphs` (default):** mounts `GraphComposer` (`features/composer/`), editing `aberration.graph/1` DAGs on `@xyflow/react`, merging bundled WebAssembly components with `/v1/components` and `/v1/components/host-models`, running Web Worker browser replays or `/v1/components/replay-graph` server replays in `ReplayScrubber`, managing `/v1/components/graphs` saved graphs, curating component promotion reviews (`ComponentCuration`) and launching monitors (`StartMonitorPanel`).
- **`Datasets` (`?view=datasets` and `?dataset=<id>`):** manages frozen Dojo datasets (`CsvImportDialog`, `HistoryImportDialog`, streaming CSV export, `labels_hidden` holdout toggle, interactive chart brush labelling, boolean-expression `PendingLabels` and `LabelSuggestions` from recorded live alarms).

### Chat (`/chat` and `/chat/:conversationId`)

`features/conversations/` provides `@`-mention autocomplete (`MentionPicker`) across nine workspace entity types (`health`, `monitor`, `component`, `graph`, `dataset`, `device`, `group`, `broker`, `reading`), responder switching (`ConnectAgent`: server `Assistant` vs external MCP agent key), and structured message-part rendering (`References`, `steps`, `ComponentCard` with inline review approval, `ReplayCard` with envelope and Wasm fuel charts, `GraphCard` with inline SVG DAG preview and `GraphInspectModal` monitor launcher, and `choices`).

### Reporting and device details (`/anomalies` and `/details/*`)

- **`Anomalies` & `AnomalyInvestigation`:** cursor-paginated `POST /v1/alarms/query` filtering by source scope, reading, time window and p-value; two-phase token-locked bulk deletion (`useAlarmDeletion`); and single-event investigation (`/anomalies/:alarmId`) displaying `SensorAttributions`, trigger statistics, monitor rationale and `±5 min` context charts.
- **`Details`:** multi-chart device or broker page supporting category filters and `useLinkedChartNavigation` (`Linked` / `Independent` horizontal time-axis synchronization).

## Chart rendering and telemetry caching

- **Workspace history cache:** `CatalogueProvider` retains up to 12 recently visited inputs (capped at 32,768 combined telemetry/evidence points per session, isolated by account and cleared on sign-out) so revisiting a reading renders immediately while incremental cursor polling (`every 2 s` while mounted) fetches new arrivals. Unmounted charts stop polling immediately.
- **Bucketed averaging and peak preservation:** numeric charts default to `view=auto` (`/v1/readings/{id}/measurements/buckets`), plotting epoch-aligned bucket means with `min–max` bands over wide ranges and refining zoomed windows automatically (`HistoryViewControls` switches between `Automatic averaging` and raw samples). `summarizeDetection` buckets score traces over matching intervals by selecting the peak result while always prioritizing live alarms and muted shadow alarms over higher non-alarm scores.
- **Forecasts and attributions:** `forecast-chart.ts` and `forecast-future-chart.ts` render historical forecast lines, calibrated quantile bands, tapered outside-interval fills, forward trajectories with whisker bars at calibrated leads, and optional `Residuals` panes. `SensorAttributions` renders normalized contribution bars whenever `detector_results` carry per-feature attribution shares.
