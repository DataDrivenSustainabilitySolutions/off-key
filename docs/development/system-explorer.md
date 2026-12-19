# Monitoring workspace

How the signed-in workspace behaves: navigation, catalogue, Monitoring, Sources and Reporting.

The monitoring workspace is the signed-in application home at `/`. Login and the Monitoring navigation item lead here. The shared sidebar starts with the Workspace heading and hide control, followed immediately by the workspace links. Development and production builds include this lazy-loaded home. The former `/explorer` and `/spatial-lab` routes and the 3D experiment have been removed.

All authenticated routes share one lazy-loaded `ApplicationWorkspace`. Its single full-height sidebar (`AppSidebar`) is the only global navigation: the **Workspace** heading and hide control, the workspace links (`WorkspaceNavigation`: Monitoring, Sources, Reporting and, with `use_dojo`, Dojo; the current one has `aria-current="page"`), **Favourites** and **Collections** (`SavedNavigation`), and a footer (`SidebarFooter`) with the account menu. The footer sits outside the scrolling middle. The **Catalogue** tree (`WorkspaceCatalogue` → `CatalogueBrowser` → `ExplorerList`) is the Sources overview: `SourcesWorkspace` passes a `rootRow` renderer so each broker row carries its connection check, reading count and recording actions. The sidebar stays mounted across section changes; on phones the same component renders inside a Radix dialog drawer instead. The account menu (`ApplicationMenu`) contains Settings and Sign out. Settings opens one settings overlay (Account, Appearance, Catalogue, System status) (`SettingsOverlay`) above the current page; its section lives in the `settings` query parameter (`lib/settings-navigation.ts`), so the page underneath stays mounted, Back closes the overlay, and section switches replace history. The former `/account`, `/system/status` and `/account/settings` routes redirect into the overlay. Logout clears the session and returns to login immediately. Entity definitions are managed within Sources; old `/entities` links redirect there. Entity and monitor details retain their functional workflows; accepted detector topics use the generic `telemetry/<entity>/<reading>` contract.

## Navigation

The same tree contains brokers, entities, MQTT topics and readings in every section. `catalogue-tree.ts` flattens the navigation index into visible rows from the roots (every broker, or a chosen collection's members) and the account's expanded node keys, so collapsed branches cost nothing; `ExplorerList` virtualizes the rows. Selecting a row changes the main content (and opens a branch); its chevron, or Right/Left, only opens or closes it. The list is a set of buttons with one roving tab stop and `aria-level` on each item rather than an ARIA tree. Single-child MQTT paths fold into one row while preserving every original topic segment and the complete ancestry; a fold that ends in a reading shows the reading's display name and unit. Topics with both their own readings and subtopics show both. Several payload fields on one MQTT topic are separate reading leaves.

The `source` query parameter identifies the selected catalogue node across sections; legacy broker/topic/reading/entity links still resolve. Browser back/forward restores that selection. Catalogue search, open branches, collection, list positions and sidebar width live in `CatalogueProvider`, so switching sections or opening a source and coming back keeps them without rereading the document. Live runtime updates continue. A newly selected source (deep link, Back/Forward, page or favourite) opens its ancestors and is scrolled into view without moving focus. **All sources** clears the main-content scope while retaining the tree. **Collapse all** closes every branch. Choosing a collection narrows the roots and never changes the selection. Expanded keys (bounded to the 512 most recent), the chosen collection, folded categories, width and visibility persist in the per-account `aberration:explorer:v1:<account>` record.

Individual topic and reading rows use neutral circles rendered at 12 pixels, centered in the existing 16-pixel icon slot. A filled circle means a current preview or background recording subscription received a fresh message within the last 30 seconds. A hollow circle means it is waiting for fresh data or is not listening, distinguished by its hover text and accessible description. Retained values, old stored history, disconnected brokers and receipts outside the current preview scope do not indicate activity. Recording activity comes from bounded ingress receipt timestamps before sampling, so long recording intervals do not hide incoming traffic. Simulated preview activity is labeled explicitly. Indicators observe the existing runtime and preview subscriptions without changing collection policies or opening subscriptions for catalogue browsing.

The **Only readings with data** toggle beside the **Catalogue** heading keeps reading leaves that have ever sent data, and their ancestors: a reading with a recorded value, a receipt from the collector or a value in the live preview. A reading that went quiet stays listed; the status dot shows whether it is receiving now. `reportedNavigationIndex` builds a view of the existing index; it does not mutate the document, selection or subscription scope. Search is limited after filtering, and collection members use the filtered view; favourites stay listed. The validated `reportedOnly` preference persists per account in this browser; filtered and full lists keep separate scroll positions. A selected source without data remains selected in the main content. Empty filtered lists show **No readings have sent data yet.** and an underlined **Show all topics** button in the list area. It disables the filter without changing open branches, query or source selection.

Search reaches closed branches by name, stable ID, unit, MQTT path, payload field, or ancestor context; results are flat rows labelled with their topic and owning device or broker. Cmd/Ctrl+K navigates to the Sources overview with `focusCatalogueSearch()` navigation state and the catalogue focuses its search once it renders, from any page and with the sidebar closed; ArrowDown enters results. Up/Down and Home/End move within lists. Selecting a search result retains the search; clearing it restores the tree's previous scroll position and reveals the chosen row. Initial deep links reveal the selected source's branch. The default Monitoring view is the service list, scoped to the selected source's exact accepted inputs. Reading selections also show their preview; other source metadata is available with **Inspect source**. Browsing branches does not change the selected main-content scope.

The mobile sidebar uses an accessible modal drawer, with focus containment, Escape/backdrop dismissal, and focus returned to its opening control. Reduced-motion preferences disable navigation transitions. Light and dark themes follow the existing application theme.

The desktop sidebar has a draggable right edge. Width ranges from 240 to 480 pixels, with at least 480 pixels left for the workspace; narrower desktop windows temporarily constrain the displayed width without replacing the saved preference. Double-click resets to 288 pixels. The focused separator supports Left/Right (16 pixels), Shift+Left/Right (64 pixels), and Home/End. Escape or a cancelled pointer restores the width before the drag. Width persists per account in this browser. Dragging updates one CSS layout variable per animation frame and commits preferences only when released. Mobile continues to use its fixed-width drawer.

## Monitoring services

The home lists actual services from `/v1/monitors`: saved name, monitored scope, detector, lifecycle stage, preparation progress, last reported update and processed inputs. It has search and state filters, with Attention shown when a service reports a failure, degradation or stale status. No anomaly-count dashboard or fabricated healthy state is shown. Empty deployments offer service creation without activating any collection automatically.

The overview uses one compact status request every 20 seconds while visible, refreshing every five seconds while a service is open, without per-service Docker probes or history subscriptions. List rows are virtualized. Explicit service inspection loads its settings; Evidence mounts only the selected reading’s chart. Preparation, read-only configuration, existing static/adaptive detector settings, dynamic score/threshold charts, and stop/remove actions retain the real backend lifecycle. Unsupported pause/resume and notification-delivery controls are not presented.

`/?service=<stable-service-id>` restores a selected monitor; `tab` and `stream` select its detail tab and evidence input. Service names save quietly on Enter or blur through a `PATCH /v1/monitors/<id>` that needs `manage_monitors` and persist in the database’s launch metadata. Workload names, IDs and subscriptions remain stable. Restart capture preserves saved service names. Detail settings exclude connection credentials.

**Create** opens monitoring setup. Input pickers retain the broker/entity labels and offer only entities with at least one numeric reading receiving fresh data, using the same 30-second activity predicate as **Online topics only**. Choices update with existing recording/preview observations and expire every second while the picker is open. Filtering does not change the selected entity, its configured readings, collection policies, or existing services. Setup links to Sources for recording configuration, then configures a static or adaptive detector using the acknowledged numeric input bindings. Starting remains disabled until collection is applied. A reading’s Configure monitoring link uses `/?create=monitoring&reading=<stable-reading-id>`; its input is preselected. Active ownership prevents a second service from claiming a reading. A successful launch opens the returned service ID.

Stars save device, reading and monitor favourites to the member's account on the server, so they follow it to every browser. Service favourites have their own filter in the Monitoring list; reading favourites remain MQTT source shortcuts in the shared sidebar. Display-name edits do not break them. They do not alter catalogue structure or collection policy and are not included in catalogue export. Stored unresolved references are retained during temporary failures or loading.

Notification recipients remain deployment-managed. The existing anomaly email endpoint is preserved; this first version does not claim per-service subscriptions or a record of delivered alerts.

## Catalogue

Catalogue names and structural changes use the revisioned `/v1/catalogue` API and its permission checks. Enter or leaving an inline name field saves; Escape cancels. A rejected or conflicting save is never presented as successful.

Shared groups remain part of the saved system definition and are labelled **Collections** in the sidebar, settings and structure editor. Their dropdown preserves the saved names and membership counts and narrows the catalogue on Sources to each collection. There is no personal grouping: no membership editor, personal scopes, color overlays, or workspace export. Personal groups saved by older versions are dropped on the next save, and a previously selected personal scope falls back to the catalogue. Ordinary navigation and sidebar visibility still persist per account.

Settings export the latest acknowledged database catalogue. Imports accept only `aberration-system` schema version 1 documents. Previous provider-specific catalogues and spatial workspace bundles are rejected before any save. Counts and scope are reviewed before explicit replacement at the captured database revision. Importing never starts a live connection.

## Performance and telemetry

TanStack Virtual renders the visible list and a small overscan buffer, including variable-height names. The navigation index and labels are built only when configuration changes. Live updates do not rebuild or reorder the catalogue. Search uses precomputed strings and limits its result list to 100 entries; refine the query for more specific matches. Service creation, service details, preview, chart code, settings, and the structure editor load separately. The explorer has no WebGL or Three.js dependency.

The existing schema limits still apply: 128 brokers, 2,048 entities, 4,096 readings, and a 1 MiB system definition. UI tests exercise 4,000 sibling topics and deeply nested MQTT paths. Supporting much larger catalogues will require server-side paging and indexed search in addition to the virtualized UI.

Live telemetry uses the existing backend MQTT session API. **Connect**, **Disconnect**, and **Retry** control the current view in every deployment. Connection states use the same labels for all data sources; generated feeds are identified separately as **Simulated data**. Values and limited history stay in memory; existing collection policies and monitoring services remain independent. Private brokers still require reachable networking and configured credential references. An imported catalogue alone does not provide that access. The isolated local deployment can run catalogue-shaped MQTT fixtures without changing the connection controls. Disconnected, waiting, and failed connections are shown honestly.

Reading charts reuse the details page's ECharts model, detector selection, threshold history, and event details. Score and evidence traces use clean continuous lines without sample markers; a threshold is a dashed line, and an adaptive score is plotted relative to it, so the line sits at 1× and a crossing changes the trace's colour (grey without an alarm, red with one). Missing evidence remains a gap, and inspection retains the exact score and threshold values. The time selector limits the history window relative to the latest available observation, so a quiet or stopped reading still opens with its last recorded data. The raw-data plot fits actual samples, with a visible marker for a single sample. Ctrl+scroll zooms, dragging pans, and the overview selects a range. Keyboard controls support +/−, Left/Right, and Home. Inspection holds absolute timestamps while new samples arrive; Full range returns to automatic fitting. Display-name edits preserve inspection; changing the input resets it.

Recorded numeric readings open without Connect: collection runs independently of the page, and their status reflects the persistent ingress rather than the temporary preview. Stored samples load independently of monitoring metadata, then poll with ingestion cursors every two seconds while the reading is visible. The latest numeric value uses the same history, showing the actual observation date and time even when no preview connection exists. A workspace-owned cache keeps up to 12 visited inputs and 32,768 combined telemetry/evidence observations. Returning displays cached data immediately while refreshing; after a longer absence it requests the latest bounded page rather than replaying an unlimited backlog. The cache is isolated by account, input definition and accepted identity, is discarded when the workspace closes, and does not subscribe to hidden readings. A fresh login loads history from the database. Boolean and text collection retain the existing latest-state persistence semantics.

The inspector's Collection controls explicitly select Off, Sample (1–3,600 seconds), or Original rate. Actions review their scope and any affected monitors before applying. Broker, entity, topic and catalogue-group scopes operate on their current reading IDs; new readings remain Off. Sources opens the same generic catalogue editor. Importing metadata does not activate a policy contained in a file: existing selections survive by stable reading ID and new entries remain unselected.

## Upgrade and deployment

The catalogue migrations and what they preserve are described in [Collection](../operations/system-collection.md).

There is one catalogue runtime and one accepted topic namespace. New readings receive deterministic internal entity and reading identities. JSON Pointer bindings support multiple fields on an arbitrary upstream MQTT topic. Importing or adding a reading leaves it Off; an existing selection is retained by stable reading ID. Active monitors must stop before an input or its collection cadence changes.

Production readiness checks the generic catalogue's matching ingress and collector revision, including idle catalogues with all inputs Off. The ingress controller uses an independent advisory lock so it cannot block account administration or schema migrations. Preview and persistent collection share operator access configuration: network reachability, allowlists, credentials and TLS requirements determine access to private sources.

The production rehearsal exercises real upstream MQTT ingestion, recording, adaptive score/threshold evidence and browser monitoring journeys. Database backup/restore followed by repeated deployment checks retained accounts and roles, a remembered session, a pending invitation, favourites, alarms, catalogue and monitor settings, recorded and newly collected history and a single restarted worker. Synthetic brokers and disposable credentials belong only to the rehearsal.

Persistent selected subscriptions run directly inside core's collector independently of browser leases, writing through a bounded in-memory buffer into TimescaleDB. Only admitted fresh numeric observations enter telemetry history and the accepted detector feed; boolean/text/identifier observations keep the existing latest-state persistence behavior. Retained snapshots establish state but do not become fresh detector input. Configuration generations prevent queued observations from an earlier mapping entering a new mapping. Explicit Off removes subscriptions and stops admission; existing numeric history is preserved. Active monitors must be paused before their inputs or collection cadence change.

Temporary Connect leases subscribe only to readings that need a preview in the focused scope and use the union of active viewers' selections. Recorded numeric readings use database history instead of a duplicate preview subscription. Browsing metadata without a focused selection opens no upstream subscriptions. Changing topics on a healthy broker updates subscriptions on the existing MQTT connection; leaving a broker releases its worker. Previously observed preview samples remain in the same fixed global buffer across scope resets and hidden-tab pauses, with timestamp deduplication when snapshots replay. Disconnect, account/input-definition changes and buffer limits still clear or expire temporary data. This path never activates collection or invents values for unobserved intervals. Collection status and latest recorded values poll a compact scoped API; stored history and monitoring evidence poll only for the selected reading. Scores and dynamic thresholds retain the details chart's behavior. The Configure monitoring link opens integrated service creation with the selected reading preselected and catalogue names displayed.

Operator broker allowlists, credential references and network access remain required. `SYSTEM_COLLECTION_ENABLED` controls persistent ingestion independently of `SYSTEM_LIVE_ENABLED`. Catalogue exports never contain broker credentials or routes.

For an existing isolated local deployment, rebuild the frontend, core and RADAR images using the configured `dev/local` Compose project. Stop application writers, run the packaged migration action once, then recreate the application services. Preserve database volumes, existing monitor workloads and private configuration. Do not reapply the synthetic fixture when testing a saved private catalogue. See [local deployment](local-deployment.md) for initial setup.

## Shared interface

`App.css` owns semantic colors, typography, spacing and component states. `ApplicationWorkspace` owns the sidebar/drawer, resize control, the standalone reopen control shown when the sidebar is hidden or on phones without adding a header row, and a Suspense boundary around routed main content. `CatalogueProvider` owns one `useSystemDocument`, navigation index, live preview instance, account-scoped preferences and history cache. Runtime-only updates retain the document/index identity. `WorkspaceNavigation` supplies the workspace links; `SidebarFooter` and `ApplicationMenu` share settings and account controls. `PageShell` sets content width and spacing. The explorer uses those tokens rather than a separate palette. Auth, forms, tables, menus, dialogs and empty/error/loading states use the same restrained surfaces. Authentication screens use an unbranded form on warm grey or charcoal, with typography and controls drawn from the public website. Their scoped styles live in `components/auth-layout.css`; the login heading is visible and the background has no repeating pattern. Mobile controls have 44-pixel targets, including the catalogue tools on Sources and popover actions inside the navigation drawer. Broker and entity definitions display their actual catalogue metadata; user-provided labels and MQTT paths remain verbatim.

## Sources

`/sources` is a setup destination inside the shared layout. Entity selection shows
its metadata and registered readings; individual readings lead to their recording
configuration. Broker and topic policies retain their MQTT meaning across all
entities on that broker, with that scope explained in the topic inspector.
Catalogue settings supports adding entities and editing existing definitions,
including entities with no readings, without a separate entity directory.
Returning to Monitoring restores its previous inspection when the source matches,
or the explicit service setup return path. Unsaved recording changes block section
changes, broker changes and leaving a recording scope; cancellation preserves the
draft and source selection. Structural catalogue editing stays disabled while a
recording draft is dirty. Row selection changes the main content; chevrons browse.
Recording controls live here, with inheritance, child exceptions, future-reading opt-in,
preview counts, affected-monitor confirmation, and one Apply action. Members inspect
without editing. Catalogue settings remain available without opening automatically.

The catalogue settings dialog is owned by the shared layout in every section.
It shows the current catalogue's actual counts, explains each creation action, and
provides separate import and export rows and an existing-entity
chooser. A selected JSON file is reviewed with its name and contents before explicit
replacement at the captured revision. Export remains available when editing is
unavailable. The dialog follows both themes and reflows for narrow screens.

Monitoring remains the default destination. Setup detours preserve the service draft
and selected inputs in account-scoped memory. Returning through the sidebar restores the
Monitoring URL, search, filters, sidebar positions, and chart inspection. The bounded
history cache and live-preview instance belong to the shared layout; unmounted charts stop polling. Logout
or account changes clear this memory. Colours use the shared semantic theme tokens.

## Reporting

Reporting uses the same selected source to filter events and summary metrics by
runtime entity/reading identities. Multivariate events match any participating
selected reading. Legacy multivariate events without a recorded sensor set match
only when the full runtime entity is selected. Missing sources produce an empty
scope with a clear reset action, rather than showing unrelated events.
