# Designs

The **Designs** workspace (`/designs`, backed by the Dojo engine) is the offline workbench for building detection graphs, curating frozen benchmark datasets and replaying designs before anything runs on live traffic.

Nothing in **Designs** claims live readings, writes to **Reporting** or sends alert emails.

## Two views

Use the switcher at the top of **Designs** to move between:

| View | Route | Purpose |
| --- | --- | --- |
| **Graphs** | `/designs` | The visual [Composer](composer.md) for authoring, saving, replaying and launching `aberration.graph/1` component graphs. |
| **Datasets** | `/designs?view=datasets` | Frozen time-series datasets with anomaly labels and holdout controls (requires **Use Designs**). |

## Datasets

Unlike live `telemetry` hypertables—which age out under `TELEMETRY_RETENTION_DAYS` and follow catalogue edits—a Dojo dataset is an immutable snapshot. Two replays against the same dataset always read the exact same timestamps and values.

### Creating and exporting datasets

| Method | How |
| --- | --- |
| **Upload CSV** | Upload a `.csv`, `.tsv` or `.txt` file (up to 100 MB, 64 series and 5,000,000 points). Supports **One column per series** (`wide`, with an optional `0`/`1` **Label column** converted automatically into anomaly intervals) and **One row per value** (`long`, with `series`, `timestamp` and `value` columns). Timestamps accept ISO 8601 or UTC Unix epoch seconds/milliseconds. |
| **Copy recorded readings** | Select a broker or device, pick numeric readings, and snapshot **Everything stored**, **Last 30 days**, **Last 7 days**, **Last 24 hours** or a **Custom** window. Available both on **Datasets** and via the flask **Copy to Designs** button on any Source or Device details page. |
| **Export CSV** | Open any dataset and click **Export CSV** to stream a wide CSV (including a `0`/`1` label column when labels exist) that round-trips cleanly back into **Upload CSV** or the local `aberration-host` CLI. |

## Labels and ground truth

Labels mark known fault or anomaly intervals (`[From, To]` with an optional note) on a dataset so graph replays can compute precision, recall and detection delay. Labels within a dataset may touch at their endpoints but cannot overlap (up to 500 labels per dataset).

Open a dataset to add or curate labels in three ways:

1. **Mark directly on the chart:** click **Mark in the chart**, drag across the anomalous window on the interactive multi-series plot, add an optional note, and click **Add label**.
2. **Proposed labels (rules and agents):** enter a boolean expression over series names under **Proposed labels** (for example `flow < 12 and pump_speed > 1400`, with minimum duration and gap-merging thresholds) and click **Find intervals**, or review intervals proposed by an [agent](agents.md) via `propose_labels`. Pending proposals never affect evaluation scores until a member clicks **Add as label** (or **Add all as labels**).
3. **Recorded alarms:** on datasets copied from catalogue history, **Recorded alarms** automatically groups alarms that live monitors raised during that window into candidate intervals you can adjust or accept with one click.

## Holdout labels for agent evaluation

When benchmarking an agent that designs or tunes monitors, check **Hide labels from agent keys** during dataset import—or toggle **Hide labels from agents** on the dataset detail header (`labels_hidden: true`):

- **Members** retain full visibility of labels, CSV label exports and label-scored replay metrics.
- **Agent keys** can still read the dataset's raw time-series values and statistical series profiles, and can replay graphs on it to see where their design fires—but labels, pending labels, label suggestions, labelled CSV exports and `label_evaluation` scores are withheld (`403` on oracle-exposing writes such as fault injection or pending-label proposals).

This lets an operator or automated harness evaluate an agent's proposed graph on held-out ground truth without risking test-set leakage.

## Synthetic fault injection and graph evaluation

When historical recordings contain few real failures, agents and scripts can create fault-injected dataset copies (`POST /v1/dojo/datasets/{dataset_id}/faults`, or in one call via the `replay_graph` MCP tool's `faults` parameter):

- Supported fault kinds: `step`, `drift`, `gain`, `noise` (variance inflation), `spike` (single or periodic `spike_every` trains), `freeze` (stuck sensor), `gap` (dropped samples) and `out_of_range` (impossible constant), optionally spanning multiple co-affected series with gradual `onset_seconds` and `recovery_seconds`.
- Fault magnitudes default to multiples (`sigmas`, default `3`) of each series' short-term noise, and each planted fault is recorded automatically as a ground-truth label on the new dataset copy.
- Replaying a component graph (`POST /v1/components/replay-graph`) against a labelled or fault-injected dataset returns tick-level firings, peak and per-firing multivariate sensor attributions, and `label_evaluation` metrics (precision, recall / faults caught, false-alarm rate and median detection delay).

For the architectural principles behind the Dojo's contracts, see [Dojo as a testbed](../development/dojo.md).
