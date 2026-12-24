# Monitors

A monitor runs a pinned component graph continuously on live recorded readings, scoring each aligned observation and recording evidence and alarms.

## Create a monitor

Monitors are created from a component graph either visually in the [Composer](composer.md) or conversationally in [Chat](agents.md#chat-with-an-agent):

1. Click **Create** on **Monitoring** (or **Create monitor** on a source, which pre-binds that source's readings) to open the **Graphs** view in **Designs**.
2. Build a graph from library components or pick a starter template (**Timestral forecast monitor** or **Multivariate correlation monitor**), and replay it on recorded data to check its behavior.
3. Open **Start monitor**, bind each graph input to recorded numeric readings, choose **Run in shadow mode** or clear it for a live monitor, and start.

| Requirement | Rule |
| --- | --- |
| **Recorded numeric inputs** | Every bound reading must be a **Number** with recording enabled in [Sources](sources.md). |
| **Reading ownership** | A **live** monitor claims its readings exclusively—stop or remove it before binding those readings to another live monitor. **Shadow** monitors do not claim readings exclusively and can run alongside a live monitor or other shadow monitors on the same readings. |
| **Component approval** | Shadow monitors accept `tested`, `reviewed` and built-in components. Live monitors require every custom component to hold an approved `live` review (see [Components](steps.md#custom-components-promotion-stages-and-reviews)). |

## Monitor list and phases

The **Monitoring** table lists each monitor's name and source, bound readings, current phase and anomalies raised in the last 24 hours. Filter tabs narrow the list to **All**, **Watching**, **Preparing**, **Stopped**, and—whenever relevant—**Attention**, **Pinned** and **Ended**. Monitors requiring attention sort to the top.

| Phase | Meaning |
| --- | --- |
| **Starting** | Workload row is scheduled and waiting for a RADAR worker replica to lease it and initialize the graph. |
| **Waiting for data** | Running, but one or more bound readings have not emitted a fresh observation yet. |
| **Learning**, **Calibrating**, **Training** | Stateful components or windows are warming up before scoring begins. |
| **Watching** | Scoring observations live and raising alarms when unwired terminal event or alarm ports fire. |
| **Shadow** | Scoring observations identically to a live monitor while muting all alarms and notifications. |
| **Stopped** / **Ended** | Execution has stopped. Ended monitors appear exclusively under the **Ended** filter tab so their historical evidence remains inspectable. |

Amber or red badges fall under **Attention**: **Failed**, **No recent status**, **No recent inputs**, **No recent evaluations**, **Persistence delayed**, **Coverage gap** or **Degraded**. The subtitle beneath the badge names the affected reading or failure reason.

## Shadow runs

Starting a monitor with **Run in shadow mode** enabled (the default in **Start monitor**) runs the exact same WebAssembly graph and host-backed models against live telemetry without writing rows to **Reporting** or sending alert emails. Every tick where the graph would have alarmed is stored in `monitoring_evidence` as muted evidence and drawn as an open circle on the score chart.

On a shadow monitor's **Overview** tab, the review card summarizes how long it has been running, how many muted alarm episodes it recorded (and their daily rate), and any replay evidence recorded in its rationale:

- **Take live** opens the monitor's graph and bindings in the Composer with shadow mode cleared so you can launch it as a live monitor.
- **Stop** ends the shadow run while keeping its recorded evidence for review.

## Inspecting a monitor

Selecting a monitor opens three tabs:

- **Overview:** runtime health, coverage statistics, shadow review controls, and—when started with a rationale—a collapsible rationale card showing **Watches**, **Why this design**, **Evidence**, **Limits** and the chronological **Starts and stops** log.
- **Evidence:** stacked, time-synchronized charts for up to six bound readings, forecasts and calibrated intervals, port outputs, anomaly scores against threshold, and **Latest sensor contributions** for multivariate models (see [Alarms and evidence](evidence.md)).
- **Configuration:** the pinned `aberration.graph/1` topology, component digests, settings and reading bindings. Use **Open in composer** in the actions menu to load the graph into **Designs** for editing or replacement.

## Silence detection

In addition to running its component graph, every **live** monitor watches its bound readings for unexpected silence:

- If a reading defines **Longest expected quiet** in [Sources](sources.md#readings), that limit applies immediately from startup.
- Otherwise, once the monitor has observed a reading for at least 24 hours, it tracks the longest gap seen over the past day and raises one **Reading went silent** alarm if the reading stays quiet past 1.5× that longest gap (and beyond its staleness window).

Silence alarms record how long the reading was quiet, appear in **Reporting** and on reading charts, and re-arm only after the reading sends a fresh value again. Shadow monitors suppress silence alarms.

## Observation time and alignment

Readings bound to the same monitor often arrive at different cadences. RADAR aligns them into discrete ticks before stepping the component graph:

- Each sample uses its source `timestamp` when provided (with bounded out-of-order reordering), falling back to server receipt time (`received_at`).
- Non-monotonic timestamps for the same reading or timestamps far in the future are rejected and counted in coverage diagnostics.
- During catch-up after a restart, the alignment clock advances by recorded timestamps so backlog data is evaluated under the same timing rules as live traffic; once caught up, it follows wall-clock time so stalled readings are detected promptly.
- A reading's latest value remains valid for three typical arrival intervals (at least 30 seconds by default, or up to the graph's optional `max_stale_ms` hold window). Ticks lacking a fresh value are skipped or passed as missing according to the component's input shape (`per-feature` vs `joint`) and recorded under coverage metrics when dropped.

## Stop, remove and erase

1. Open the monitor's actions menu and select **Stop and remove monitor** (or **Remove monitor** if already stopped).
2. Leave **Also erase its results and anomalies now** unchecked to move the monitor to the **Ended** tab with its historical evidence and alarms intact, or check it to purge all data immediately.

Removing a live monitor immediately releases its exclusive reading claims once worker shutdown is confirmed. For monitors kept under **Ended**, choosing **Erase its data** later previews the exact count of stored evidence rows and alarms before permanently deleting them.

## Troubleshooting

| Symptom | Likely cause | Action |
| --- | --- | --- |
| Start is refused | A reading is already claimed by a live monitor, is not recorded, or a custom component lacks review approval | Check active monitors on the reading's Source page, verify recording is on, or approve the component review in Composer/Chat. |
| Monitor stays in **Waiting for data** | One or more bound readings have not published fresh telemetry | Check the reading's activity dot and collector health on **Sources**. |
| `waiting_for_model` status on a forecaster monitor | Pretrained checkpoint weights are still downloading or `forecast` is unreachable | Trigger **Download** on the model card or inspect the `forecast` service; scoring resumes automatically once ready. |
| Evidence appears without alarms | Terminal scores or events have not crossed rule thresholds, or the monitor is running in **Shadow** mode | Check whether the phase badge reads **Shadow**, and inspect the score trace on the **Evidence** tab. |
