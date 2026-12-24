# Alarms and evidence

Every scored observation is persisted as evidence so every alarm can be traced back to the input values, forecasts, scores and sensor contributions that produced it.

**Reporting** (`/anomalies`) lists fleet-wide alarms; **Evidence** charts on monitors, sources and device detail pages plot the underlying scores, bands and triggers.

## Reporting and alarm investigation

1. Open **Reporting** to browse alarms grouped by day, showing each alarm's source, detection summary, involved readings and numeric result.
2. Filter by **Source**, **Reading**, **Time range** (`Last 24 hours`, `Last 7 days`, `Last 30 days` or `Any time`) and **p-value** (for probability-calibrated events).
3. Select an alarm's detection link to open its **Anomaly investigation** view (`/anomalies/:alarmId`), or select its source link to jump straight to that device's charts centered around the event.

| Action | Effect |
| --- | --- |
| **Copy anomaly link** | Copies a deep link to the investigation view for another signed-in member. |
| **Originating monitor** | Opens the **Evidence** tab of the monitor that raised the alarm. |
| **Copy to Designs** | Copies the device's recorded telemetry into a frozen dataset in [Designs](dojo.md) for offline replay. |
| **Technical details** | Reveals the event ID and raw metadata for API queries and operator logs. |
| **Delete** / **Delete all** | Previews and freezes the exact matching alarm selection (so newly arriving alarms are never caught in an in-flight delete) before permanently removing them. Requires **Manage alarms**. |

Live alarms are also batched once per minute into alert emails sent to `ANOMALY_ALERT_RECIPIENTS`, each linking directly to its investigation view. Statistical scores and p-values measure how unusual an observation is relative to past data, not physical or operational severity.

## Sensor attributions

When a multivariate monitor raises an alarm across several readings together:

- **Attributed models** (such as `window-scorer@0.1.0` running PCA reconstruction or Mahalanobis distance) compute per-reading contribution scores on every scored window. Aberration normalizes those scores into percentage bars (**Estimated sensor contributions** in Anomaly investigation, **Latest sensor contributions** on a monitor's **Evidence** tab, and **Sensor contributions** in Composer replays) so you can immediately see which reading drove the score—for example, flow accounting for 64% while outlet pressure still looks normal.
- **Unattributed joint models** (such as `half-space-trees@0.1.0`) display all participating readings with a joint-result notice rather than guessing single-sensor blame.

## Reading the charts

Monitor **Evidence** tabs, **Sources** previews and **Device details** pages stack synchronized panes sharing a single time axis, zoom range and crosshair:

| Pane | Shows |
| --- | --- |
| **Reading(s)** | Recorded telemetry values (up to six stacked reading panes on a monitor's **Evidence** tab, each with its own vertical scale; on **Device details**, toggle **Linked** / **Independent** to lock or unlock horizontal pan/zoom across charts). Unscored recent arrivals appear as pending points (`awaiting score`). |
| **Forecast & interval** | For forecaster steps (`timestral-forecaster@0.1.0`): historical expected values as a dashed line with the calibrated quantile interval shaded around it, plus the latest forward trajectory with vertical whisker bars at calibrated future leads. |
| **Residuals** | Optional toggle below a forecast chart plotting `observed − expected` around zero with its interval band. |
| **Detector inputs** | Derived feature series entering a model whenever upstream transforms modified the raw readings. |
| **Scores / sequential evidence** | Anomaly score (plotted relative to its dashed threshold line) or logarithmic sequential evidence. |
| **Anomaly strip** | Compact timeline beneath the chart marking every alarm episode across the full history range. On a reading watched by multiple monitors, switch between **Raw data** (showing all monitors color-coded on one strip) and individual monitors. |

| Visual mark | Meaning |
| --- | --- |
| **Red line or shaded band** | Active live alarm episode (consecutive alarmed ticks merge into one band). |
| **Darker grey trace above threshold** | Score crossed a threshold without triggering an alarm (for example, waiting for a downstream rule). |
| **Open circle on score line** | Muted alarm: an observation where the graph fired during a **Shadow** run (or while muted by post-processing) without raising a live alarm. |
| **Tapered fill outside forecast band** | Observation fell outside the forecast interval without triggering the alarm rule—expected occasionally by construction (for example, roughly 10% of normal points lie outside a 90% interval). |

## Automatic averaging

Over wide time spans, numeric charts render **automatic interval averages**: readings and derived features display the bucket mean with a shaded `min–max` range band, while score panes plot the peak result in each bucket (always prioritizing alarm and muted-alarm ticks over quiet scores so an alarm never disappears when zoomed out).

Zooming in refines the visible window automatically. Click the waveform **Automatic averaging** toggle to switch to raw unaveraged samples across the range, or **Show values** to inspect the underlying tabular timestamps and numbers.

## Retention

Telemetry, monitoring evidence and alarms are retained for `TELEMETRY_RETENTION_DAYS` (14 days by default, optionally bounded by `TELEMETRY_STORAGE_CAP_GB`), visible under **Settings → System status**. Stopping or removing a monitor keeps its historical evidence and alarms until you explicitly choose **Erase its data** or they age past the retention window.
