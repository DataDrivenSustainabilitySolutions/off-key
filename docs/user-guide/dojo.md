# Designs

The **Designs** workspace is the Dojo: it tries detection designs on stored data before anything is monitored live. Nothing in it claims readings, starts monitors or writes to Reporting.

A run replays a dataset in time order through the same alignment, learning and scoring as a live monitor, so a test predicts live behaviour. The Dojo needs the permission to use it.

## Overview

| View | Holds |
| --- | --- |
| **Datasets** | Your own data: uploads and copies of recorded readings. |
| **Experiments** | Several designs over several datasets, with settings varied and repeated. |
| **Investigations** | Questions, and the record of how they were answered. |

## Datasets

A dataset is frozen: retention and catalogue edits never change it.

| Source | How |
| --- | --- |
| A file | **Upload CSV**. A **Label column** of 0 and 1 marks known anomalies. |
| Recorded readings | **Copy recorded readings** lets you pick a device or broker directly and copy everything stored, the last 30 days, 7 days or 24 hours, or a custom window. **Copy to Designs** on any Source or Details page does the same. |

Open any dataset and choose **Export CSV** to download its series (and a 0/1 label column when labels are present) for local replay or moving recordings between stacks.

## Labels

A label marks a known problem. Open a dataset, choose **Mark in the chart** and drag across the problem, or type the window, then **Add label**. Labels may touch but not overlap.

Choose **Hide labels from agents** on a dataset (or check **Hide labels from agent keys** when importing) to hold out its labels and label-scored metrics from agent keys while keeping full access for members.

For a dataset copied from recorded readings, **Recorded alarms** lists the alarms live monitors raised in its time span. **Add as label** keeps one as it is.

## Runs

1. Open a dataset and choose **Runs**.
2. Choose a template or a design from the library.
3. Check which series feeds each input, and start the run.

**Compare calibration methods** has the run also try the fixed split and every method that adapts on its own scores. **Use as template** saves a finished run's design; **Start a monitor** opens it in Monitoring with the readings its series were copied from.

## Comparison

**Comparison** puts up to six finished runs side by side: their alarms under the values, and their metrics in one table. The best value of each metric is bold. Editing a label re-scores every run.

| Metric | Says |
| --- | --- |
| Labels detected | How many labelled problems raised an alarm. |
| Median delay | How long after a label began the alarm came. |
| False alarms per day | Alarms outside every label. |
| VUS-PR, PR-AUC, AUROC | How well the scores rank labelled values above the rest, before any threshold. VUS-PR also credits a score that peaks just beside a label. |
| In alarm on clean data, inside labels, after labels | The share of scored values in alarm by where they lie. A high share after a label means the design learned the fault as normal. |
| Score persistence | Above 0.7, scores follow the level of the series, not what is unusual. A Lags or Change step, or a forecaster, should help. |
| Separate alarms per day | Needs no labels. |

**All metrics** shows every row; point at a name for what it measures. **Without labels** says in words what stands out in a run: a long warm-up, alarms that flap, scores that follow an input's level.

## Experiments

An experiment runs several designs over several datasets, with settings varied and repeated over seeds. Agents start them; members read them.

| On its page | |
| --- | --- |
| Table | Designs as rows, datasets as columns, mean ± standard deviation of the metric you choose. |
| **Against the baseline** | Pairs every design with the one you choose and says whether the difference could be chance. |
| **Trade-offs** | Two or more objectives and constraints. Designs that no other beats on every objective are named. |
| **Export CSV** | Every run with its metrics, dataset, design fingerprint and code version. |

## Investigations

An investigation keeps how a question was answered. **Ask a question** opens one for [agents](agents.md) to work on.

Its page leads with the status and the latest conclusion, then the record in the order it was written: protocol, evidence and cases. **Review the conclusion** accepts, questions or rejects it with a reason. Entries cannot be changed or removed.

[Dojo as a testbed](../development/dojo.md) explains the thinking behind it.
