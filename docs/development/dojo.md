# The Dojo as a testbed

The Dojo is where people and agents try detection ideas on real data before
anything runs live. This page records what it is for, the rules that keep its
findings usable by the platform, what it can do today and what is still
missing. Read it before you extend the Dojo, and update it when you change one
of its contracts.

## When to use this page

Use this page when you add a Dojo feature, when an agent needs to run an
experiment, or when you decide whether an idea belongs in the Dojo or outside
the repository. How a member uses the Dojo is in the
[web app guide](../user-guide/web-app.md#dojo-workflow); the routes are in the
[backend API reference](../reference/backend-api.md).

## Why the Dojo matters

Most of the platform's value for agents sits here. A live monitor can only be
watched; the Dojo lets an agent ask a question of real recordings, change a
design, replay it, and compare the answers, as often as it likes and without
touching a running monitor. Detection research, tuning a member's design, and
checking a change to RADAR all take that shape.

It is also the least finished part of the platform. It started as a place to
try one design on one dataset, and it grew suites, studies, fault protocols and
an MCP surface. It does not yet cover everything an experiment needs; the gaps
are listed below and are the roadmap.

## Free inside, fixed at the edges

A green-field sandbox gives an agent the most freedom: it can write any code
and any evaluation. But its findings then fit nothing. They use data the
platform does not hold, detectors RADAR cannot run, and results no member can
see. If the Dojo is as free as that, there is no reason to use it; if it is as
strict as a live monitor, nothing new can be tried in it.

So the Dojo grants as much freedom as it can and fixes only what a finding
needs to come back into the platform. Inside an experiment, anything goes.
At its edges the platform owns four contracts:

| Contract | What the platform fixes | Why |
| --- | --- | --- |
| Data in | Datasets are frozen, read-only copies of recorded readings, uploads or public benchmarks, with labels and planted faults | Two runs on one dataset are comparable, and a finding names the data it holds on |
| Steps | A detector, transform, measurement or learning policy learns, scores and exposes its state the way RADAR runs it: seeded, deterministic, within resource limits and checkpointable | What wins in the Dojo can run live without being rewritten |
| Results | One results shape: a value per observation (score, boundary, alarm, learned or withheld) and metrics per labelled window | The web app draws any experiment, so a member can see and judge it |
| Evaluation | Held-out time, repeats over seeds, and a fixed false-alarm budget | A claim that one design is better survives chance and tuning on the test data |

Today steps come from the catalog. Code an agent writes should climb a ladder:
**experimental** (runs in the Dojo only, in a sandbox), **candidate** (passes
the step contract's tests and a member's review), then **catalog** (can run in
a live monitor). Nothing an agent writes reaches a live monitor without that
review.

## What it can do today

- **Runs** replay one design over one dataset through the same alignment,
  learning and scoring as a live monitor (`off_key_mqtt_radar/dojo/replay.py`),
  optionally trying every calibration method on the same scores.
- **Data**: copies of recorded readings (`POST /v1/dojo/datasets/history`),
  CSV uploads and UCR benchmark series, all frozen; labels by hand, from
  recorded alarms or by rule.
- **Faults**: steps, drifts, gain errors, rising noise, spikes or spike trains,
  frozen values, gaps and impossible values, sized in the series' short-term
  noise, each written as a label; fault suites by seed or by the screening and
  full protocols, with practice and test seeds.
- **Studies** run one design over every dataset of a suite; two studies compare
  dataset by dataset with a Wilcoxon signed-rank test.
- **Metrics**: detection and delay per label, false alarms per day, PR-AUC,
  VUS-PR and AUROC, diagnostics without labels, alarm shares on clean data,
  inside labels and after them, and for a design with a learning policy, what it
  did not learn.
- **Learning policy**: a design can choose whether its detectors learn from
  alarms (experimental), so a run can test whether a monitor learns a fault as
  normal.
- **Agents** reach datasets, runs, suites and studies with an agent key, over
  REST or the MCP tools (`test_design`, `get_test`, `create_suite`,
  `run_study`, `get_study`).

## What is missing

In the order they are planned:

1. **A designs × suites matrix**: several designs over several suites in one
   request, repeats over seeds and fault positions with their spread, the
   stretch before each fault, and a results table exported with the dataset
   ids, design fingerprints and code version it came from.
2. **Replay without the stack**: a command that replays a design over a file in
   process, writes the full trace with read-only probes of each step's state
   (such as a MAD median or a forecaster level) and pluggable measurements, and
   handles recordings of millions of values. Coding agents and pytest can then
   run experiments without a database.
3. **Baselines outside the catalog**: ADWIN, Page-Hinkley, and CUSUM or EWMA on
   the raw reading, as detector steps.
4. **Agent-written steps**: the sandbox and the step contract's tests behind
   the experimental and candidate rungs of the ladder.
5. **MCP gaps**: calibration comparison, study comparison, run cancel and
   benchmark import as tools, and dataset export to move recordings between
   stacks.

When one of these lands, move it into the list above and say how it keeps the
four contracts.
