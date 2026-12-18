# Dojo as a testbed

The Dojo is where people and agents try detection ideas on real data before anything runs live.

This page records what it is for, the rules that keep its findings usable by the platform, what it can do today and what is still missing. Read it before you extend the Dojo, and update it when you change one of its contracts.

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
| Data in | Datasets are frozen, read-only copies of recorded readings or uploads, with labels and planted faults | Two runs on one dataset are comparable, and a finding names the data it holds on |
| Steps | A detector, transform, measurement or learning policy learns, scores and exposes its state the way RADAR runs it: seeded, deterministic, within resource limits and checkpointable | What wins in the Dojo can run live without being rewritten |
| Results | One results shape: a value per observation (score, boundary, alarm, learned or withheld) and metrics per labelled window, and a finding a member can review in the web app | The web app draws any experiment, so a member can see and judge it without reading code or logs |
| Evaluation | Not the protocol, only its integrity: data the proposer never reads, a protocol committed before the results, and a log of every attempt | A claim that one design is better survives chance and tuning on the test data |

Steps use the pipeline's primitives: an agent composes the ones that exist or
writes new ones that fit the step structure. Today steps come from the catalog.
Code an agent writes should climb a ladder: **experimental** (runs in the Dojo
only, in a sandbox), **candidate** (passes the step contract's tests and a
member's review), then **catalog** (can run in a live monitor). A new
primitive meets a higher bar than a new composition of existing ones, and
nothing an agent writes reaches a live monitor without that review.

The ladder ends in the composer. A promoted step is a component like any
built-in one: the same kinds, declared settings and state, so the composer,
validation, probes and RADAR need no special case. The palette shows each
block's rung, author, tests and the evidence that promoted it; experimental
and candidate blocks appear only in the Dojo. The library then grows from
experiments instead of staying a fixed catalog.

### Fixed edges are reviewable edges

A finding is only as good as a member's ability to check it. Whatever an agent
did inside, what comes out must be easy to review in the web app: what was
asked, the protocol it committed to, how many attempts it took, the result in
the platform's own charts and tables, and a summary in plain words with links
to the runs behind it. Show rather than tell wherever possible: a chart
of the scores and alarms over the data, arms side by side with their spread,
where a design caught a fault and where it missed one. A table or a number
comes second to a picture a member can read at a glance. A member should judge a claim in minutes, and accept,
question or reject it there. Where the web app cannot show a kind of finding
yet, that is a gap in the Dojo, not a reason to hand over a file.

### Evaluation is free, its integrity is not

How to judge a design depends on the problem: which faults matter, what a miss
costs against a false alarm, how late an alarm may come. So an agent owns its
evaluation protocol: its metrics, splits, measurements and success criteria,
however unusual. Checks and balances come from roles rather than one fixed
scheme: a proposer builds a design, an evaluator judges it, a red team tries to
break the winner, and a member signs off before anything runs live.

Agents in these roles share blind spots, so the platform enforces three rules
instead of leaving them to an agent's judgement:

1. **Data separation.** The evaluator holds back data the proposer can never
   read, as an access rule. Test suites already keep where their faults lie
   from keys.
2. **Commit before results.** The evaluator's protocol is frozen before the
   candidate runs.
3. **Every attempt is logged.** An append-only record shows how many tries a
   winner took.

Planted faults are a proxy. Operator answers and confirmed incidents are the
ground truth a protocol should reach for when a member's data has them, and a
member's written objective (alarm budget, the faults that matter, the cost of
a miss and a false alarm, latency) says what a protocol should measure.

## One question, three depths

The same Dojo has to serve three kinds of task, and each builds on the one
before:

1. **Improve a metric.** "Raise VUS-PR on this suite" is a grid, a table and
   a baseline comparison. It must stay this simple.
2. **Trade metrics off.** Most real choices weigh several things: detection
   against false alarms per day against replay cost, with some limits that
   are not negotiable. There is rarely one best design, but there is a front
   of designs nothing else beats on every count, and the choice among them is
   the member's. Objectives carry a direction, constraints rule arms out, and
   the front is drawn so a member sees the trade, not a single winner.
3. **Improve a method.** Some questions end in a number but are really about
   how to get there, such as whether a monitor should learn from what it
   alarmed on. The answer is a changed method backed by quantitative
   evidence, annotated cases and judgements a person can check. The Dojo
   records the question, the evidence and the judgement together, so a
   member reviews the reasoning and not only the result.

Each depth reuses the one below: an investigation cites experiments, and an
experiment's front is read from the same metrics as its table.

## General, not tailored

Every Dojo feature serves a whole class of experiments, never the question at
hand. When one study needs something, build the general tool that study is an
instance of: a parameter grid rather than one setting to vary, any metric by
name rather than a new column, repeats over any seed rather than one kind of
repeat, a pluggable measurement rather than a fixed one. A study that cannot
be expressed is a gap in the Dojo, recorded below, not a special case.

## What it can do today

- **Runs** replay one design over one dataset through the same alignment,
  learning and scoring as a live monitor (`off_key_radar/dojo/replay.py`),
  optionally trying every calibration method on the same scores.
- **Data**: copies of recorded readings (`POST /v1/dojo/datasets/history`)
  and CSV uploads (`POST /v1/dojo/datasets/csv`, open to members and agent
  keys), all frozen; streaming wide CSV export
  (`GET /v1/dojo/datasets/{dataset_id}/csv`, optionally with a 0/1 label
  column) that round-trips back into CSV upload and feeds
  `off_key_radar.dojo.local` directly; labels by hand, from recorded alarms
  or by rule.
- **Holdout labels**: members can mark any dataset (at upload/history-copy time
  via `hide_labels=true`, or later via `PATCH /v1/dojo/datasets/{dataset_id}`)
  as hiding its labels from agent keys. Members keep full access to ground-truth
  labels and scored metrics; agent keys cannot read labels, pending labels,
  label suggestions, profile labels, labelled CSV exports, or label-derived
  metrics across runs, reports, calibration comparisons, suites, studies, and
  experiments, and are refused overlap-oracle writes (fault injection and
  pending-label proposals). This keeps the contracts: an external evaluator or
  member scores any harness's submitted designs against held-out datasets without
  duplicating data or code paths.
- **Faults**: steps, drifts, gain errors, rising noise, spikes or spike trains,
  frozen values, gaps and impossible values, sized in the series' short-term
  noise, each written as a label; fault suites by seed or by the screening and
  full protocols, with practice and test seeds.
- **Studies** run one design over every dataset of a suite; two studies compare
  dataset by dataset with a Wilcoxon signed-rank test. On a protocol suite the
  study also says, per fault family and size, how well the score alone sets a
  fault apart from the clean copy before any threshold (`separation`, the
  AUROC of the fault's scores against the clean copy's), and where the clean
  copy's scores lie (`clean_scores`). An agent explores a feature this way:
  it ends the feature in `rule.score` and runs a study, without downloading
  values.
- **Experiments** run designs × setting values × suites in one request
  (`off_key_domain/services/dojo/experiments.py`). A grid key is any
  setting by its path in the design; keys named as repeats, such as a seed,
  fold into a mean and spread. The table reads any number of a run's metrics
  by path and pairs every arm with a baseline by dataset and repeat. The
  front weighs several metrics at once, each with a direction, under
  constraints, and the web app draws it as a scatter. The
  export pins every run to its dataset, design fingerprint and the code
  revision and Aberrant version that replayed it. It keeps the contracts: its
  studies are ordinary studies on frozen suites, every arm is a valid design,
  and the results shape is the runs' own.
- **Metrics**: detection and delay per label, false alarms per day, PR-AUC,
  VUS-PR and AUROC, diagnostics without labels, alarm shares on clean data and
  before, inside and after labels, for a design with a learning policy, what it
  did not learn, and what a run cost: its replay time and values per second.
- **Replay without the stack**: `python -m off_key_radar.dojo.local
  design.json data.csv --trace trace.csv` replays a design over a CSV file in
  process, through the worker's own replay, and needs no database
  (`off_key_radar/dojo/local.py`; `replay_csv` for tests). It streams the
  file and the trace, so its memory stays flat on recordings of millions of
  values; it runs at the worker's pace, a few thousand values a second for a
  small design. `--probe` reads any step's state after each result, read-only,
  by path (`<step id>.<attribute>` or `service.<attribute>`), and `--measure`
  adds measurements from any module (`package.module:factory`). The summary
  names the design fingerprint and code version, as an experiment's export
  does. It keeps the contracts: the steps run the way RADAR runs them, and
  the trace has a stored run's shape.
- **Learning policy**: a design can choose whether its detectors learn from
  alarms (experimental), so a run can test whether a monitor learns a fault as
  normal.
- **Investigations** keep how a question was answered
  (`off_key_domain/services/dojo/investigations.py`): the question
  and what was known, then a record that is only ever added to. A protocol
  says what will be measured; evidence cites one experiment, study or run,
  drawn as its front or table; a case is a window of a run and whether it
  supports or contradicts the answer, drawn with the run's values, labels and
  alarms; a conclusion may name the pipeline proposal that changes the method;
  and a member accepts, questions or rejects it. Any key adds to any
  investigation, so one agent can check another; only who opened it concludes
  it, only a member reviews it, and a key cannot delete a run an
  investigation cites. The page marks a protocol written after the first
  evidence. It keeps the contracts: it cites the platform's own runs and
  experiments rather than copying results, and a member reviews it in the web
  app.
- **Agents** reach datasets, runs, suites, studies, experiments and
  investigations with an agent key, over REST or the MCP tools
  (`test_design`, `get_test`, `create_suite`, `run_study`, `get_study`,
  `run_experiment`, `get_experiment`, `investigate`, `get_investigation`).
- **Test report**: `GET /dojo/runs/{run_id}/report` is what a finished run
  found, in one answer: its metrics, its separate alarms (alarmed results in a
  row make one, the same episodes the diagnostics count), false alarms first,
  how many a day, and the results around the first few
  (`off_key_domain/services/dojo/report.py`). `get_test` only formats it, so
  REST and MCP give one caller the same answer. A dataset with hidden labels or
  a copy made by a test suite keeps hidden labels from keys: the labels,
  dataset, metrics, comparison, study and report routes leave hidden labels out
  for a key and give them to a member.

## What is missing

In the order they are planned:

1. **Agent-written steps**: the sandbox and the step contract's tests behind
   the experimental and candidate rungs of the ladder, so an agent can bring
   any primitive it needs, such as a comparison method the catalog lacks.
2. **Integrity of evaluation**: protocols committed before a candidate runs,
   and an append-only log of attempts.
3. **Ground truth from members**: operator answers and confirmed incidents as
   labels, and a written objective per member that protocols can read.
4. **Experiments in the web app**: starting one there, not only through agents
   and the API.
5. **MCP gaps**: calibration comparison and run cancel as tools.

When one of these lands, move it into the list above and say how it keeps the
four contracts.
