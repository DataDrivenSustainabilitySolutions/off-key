# User guide — monitoring

This page covers how to run anomaly-monitoring workflows for monitored entities.

## When to use this page

Use this page when starting, validating, or stopping monitoring workloads from the UI.

## Audience

- Operators managing anomaly-monitoring workloads.

## What monitoring does

- Starts one RADAR workload for the selected numeric readings, always as a monitoring pipeline.
- Runs either a static-baseline or adaptive-stream detection strategy.
- Persists monitoring evidence and detected anomaly records for the web app.

## Create a monitor

**Create** in the Monitoring workspace (`/?create=monitoring`) opens the
pipeline workbench described below. A reading's **Configure monitoring** link
opens it with that reading preselected.

When an operator sets `TACTIC_PIPELINE_AUTHORING_ENABLED=false` (also the
root `docker-compose.yml` fallback when `.env` omits it), Create shows the
form-based setup instead:

1. Select one or more currently unclaimed numeric readings.
2. Choose a monitoring strategy and model.
3. Keep the defaults for a first-run validation; tune parameters only when the baseline is understood.
4. Start monitoring. The form's configuration becomes the equivalent pipeline,
   so the started monitor is inspected, stopped and replaced like any other.
5. Observe the monitor stage, monitoring evidence, and resulting anomalies.

Either way, every selected reading must already be collected as a numeric
reading in **Sources**.

## Monitor health and coverage

Coverage in the monitor overview reports known discarded observations and possible
interruptions. RADAR currently consumes a best-effort MQTT stream without a
durable replay cursor. Queue overflow, explicit throttling, invalid inputs and
connection interruptions can leave gaps. New traffic does not repair those gaps:
the monitor keeps its coverage warning even after it resumes processing. Removing
and recreating the monitor starts a new calibration and coverage history.

Throttling is disabled by default. Operators can configure a positive aggregate
limit across all of a monitor's subscribed readings; excess observations are then
counted and reported as lost monitoring coverage.

Monitoring activity separates runtime heartbeats from valid input, inference and
evidence persistence. A running detector becomes degraded if a required input is
older than its hold limit (see [Observation time and alignment](#observation-time-and-alignment)), scoring stops, or evidence
waits too long to commit. The monitor overview names missing or stale inputs and
shows the last successful inference and evidence commit. Activity recovers when
fresh inputs and scoring resume; historical coverage warnings remain visible.

## Strategy summary

| Strategy | Best suited to | Runtime behaviour |
| --- | --- | --- |
| Static baseline | Signals with a representative training/calibration period | Trains and calibrates first, then scores later observations; exposes conformal and martingale evidence |
| Adaptive stream | Signals whose behaviour should be learned continuously | Warms up, scores each observation before learning it, and adapts its preprocessing/detector state |


## Detector and alarm semantics

A static monitor consumes consecutive, non-overlapping phases: baseline training,
calibration, and online inference. Inference produces one conformal p-value and
feeds the same ordered stream to every configured martingale tracker. Trackers may
use `power`, `simple_mixture`, or `simple_jumper` betting and may alarm on the
all-history martingale, harmonic restarted martingale, CUSUM, or
Shiryaev-Roberts statistic. An anomaly is emitted when any tracker records a new
threshold crossing. The default is power betting with epsilon `0.5`, the
restarted statistic, and threshold `100`.

The setup form is deliberately stricter than the server on one value: it asks
for a betting epsilon, minimum epsilon or jumper redistribution of at least
`0.0001`. Smaller values are almost certainly typos.

Ville thresholds on the all-history and harmonic restarted statistics retain
their anytime-valid interpretation. CUSUM and Shiryaev-Roberts thresholds are
change-detection parameters and must be calibrated for the intended null stream;
`1 / threshold` is not presented as their false-alarm probability.

A design can combine up to four detectors, such as one for each group of
readings. Each detector's score is ranked against its own calibration scores, so
detectors on different scales need no tuning. The calibration step's **Combine
detectors** setting decides how the ranks make one: **Strongest**, the default,
follows the most surprised detector, so a change that one detector sees is
enough; **Average** follows their mean, so a change has to show in several
detectors, or strongly in one. The setting appears once the design has two
detectors, and the calibration card then reads, for example, *Strongest of 2
detectors*. When every detector is fitted once, the combined rank becomes a
p-value that behaves like a single detector's, so the martingale trackers and
their thresholds keep their meaning. With a detector that learns continuously,
the design alarms when the combined rank exceeds the rule's quantile of the
combined ranks it saw during calibration, and it starts calibrating once its
slowest detector is ready.

Every ready-phase inference is persisted in `monitoring_evidence`, including the
p-value or score, sensor set, aggregate alarm flag, and bounded
`tracker_results` evidence for every configured martingale. A design that
combines detectors also records each detector's score and surprise beside the
combined value, and every inference keeps the features its detectors scored.
Charts draw each selected alarm statistic on a logarithmic secondary axis with
its threshold as a dashed line. An adaptive score is drawn as a share of the
threshold it was scored against, on an axis that doubles at each step, so its
threshold is one flat line at 1× however often it was recalibrated. Red means an
alarm and nothing else: where the score passes its threshold without an alarm,
because the detection rule waits for more results, the line only turns a darker
grey; where the monitor alarmed it turns red, and a band marks the alarm on every
pane. Evidence more
than four decades above the threshold is marked at the top edge instead of
stretching the axis. The line joins consecutive evaluations and breaks only
across a pause, such as one a Gate holds back. Detector inputs that only repeat
a reading are left out; a forecast made for such an input is drawn over the
reading. Derived features, such as phase deviations, retain their separate scale.
Unknown associations stay separate until the pipeline's reading bindings load.

For forecasters, **Forecast** draws the dashed forecast and its recorded
calibrated interval as a band on the original reading, at the exact input
timestamp the forecast evaluated. A transformed target stays on its feature
scale. The newly issued forecast continues from the latest observed value, right
of the line that marks it, on a shaded stretch that is not yet observed.

No figures sit on the chart at rest; values appear under the pointer. Where the
observed line leaves the interval, that stretch of the line is coloured and the
gap to the interval's edge is filled, so a stray value is a sliver and a lasting
departure a wedge. That alone is not an anomaly: an interval that covers 90 % of
values leaves one in ten outside by design, and inside an alarm the alarm band
tells it instead.
**Coverage**, folded under the chart, gives the share of checked values the
interval held and opens to the count behind it. Vertical red lines still mark
the monitor's alarm decision, which depends on the pipeline's detection rule.
Without a calibration step there is no interval, so there is no band, fill or
coverage.

Under the time axis, the anomaly strip shows when the monitor raised an anomaly
across the whole visible history. On a reading's page under Sources the chart
switches between **Raw data** and each monitor that watches the reading. Raw
data puts every monitor's anomalies on one strip, each in its monitor's colour;
where monitors agree the strip is striped. The pointer works as a lens that
spreads a crowded stretch apart, and pressing a colour opens that monitor's
view.

**Residuals** adds a panel with the signed residual (observed minus forecast)
and the same interval shifted around zero, with the same fill. It is off at
first and always uses evaluated observations, never future values.

The lead selector shows one recorded lead at a time. Leads count updates, not
seconds. Different detector/target/lead combinations remain separate.
**Scores** adds the score or sequential-evidence pane, with the latest result
and the alarm key below the chart.

The interval is the pair of lower and upper bounds stored with that forecast,
not a score threshold. Its label names NexCP or ACI when
the saved calibration step identifies that method; otherwise it says **Calibrated
interval**. No nominal confidence percentage is inferred. Missing bounds remain
unavailable, including configurations where a combined policy has no boundary for
an individual detector. A point forecast and residual can still be displayed.
Future values come from the forecast actually issued after the latest evaluated
observation. Target times are estimates based on recent, consistent observation
cadence; leads still count updates. After a restart or irregular timestamps,
the future line waits until timing is available. Old evidence and a forecast
service outage can also have no future trajectory. The chart never shifts an
evaluated prediction into the future or revives an older issuance as the latest.

Only the configured lead has a calibrated future interval, shown as a vertical
interval at that point. Other leads from the model remain point predictions.
Future bounds use the calibration boundary at issue, which may subsequently
adapt. Hover shows issue time, origin and estimated target time. A one-update
forecaster provides one future point, not an invented longer horizon.

Telemetry and evidence use the same payload
event timestamp and share zoom and crosshair, so observations from one inference
stay vertically aligned; receive time is used only when a publisher omits its
event timestamp.

## Reading ownership

A reading may belong to only one active monitor. TACTIC serializes
claims in PostgreSQL and rejects overlapping MQTT filters, including `+` and `#`
wildcard overlap. Topic levels are literal: for example, charger IDs `charger-1`
and `charger-10` do not overlap. Stop or remove the existing monitor before
assigning its readings elsewhere.

## Visual monitoring pipelines

The setup page is the processing graph under a compact header. The header holds
the monitor name and two shortcuts: the input summary, such as **Room · 3
readings**, opens the **Input** step, and how the detectors learn, such as
**Learns continuously**, opens **Monitor settings**. A new monitor opens at its Input step, where **Readings from** picks
the entity and **Readings to monitor** its readings; a saved template or a
monitor being replaced opens at its graph. The main actions are **Load
template**, **Save template** and **Start monitoring**. Starting a monitor never
requires saving a template.

**Load template** offers the built-in static and adaptive starting flows plus
**Your templates**; **Manage templates** opens the shared template library.
The adaptive flow starts with a **Lags** step that adds each reading's value
1, 5 and 15 minutes back, because its streaming forest judges one row at a
time and needs that context to see a pattern over time. The lags are an
example: the Lags panel's correlogram suggests ones that fit the reading.
Loading never changes the source template, and **Undo** restores the previous
flow. **Save template** stores the current graph and layout under its own
template name, independently of the monitor name. A concurrent edit keeps your
work and offers to save it as a new template.

A design also travels as a file. **Download as a file** in the **Save
template** dialog saves the graph and layout under the name and description
entered there, as `<name>.design.json`, without saving a template. **Open a
file…** under **Load template** opens such a file, and so does dropping it on
the canvas. The opened design takes the place of the one on the canvas, and
**Undo** brings that one back. A file that is not a design, or whose design
cannot be read, is refused with the reason. The file holds no readings, so map
them at the Input step as after loading a template. Its format is described
under [Design file](../reference/design-file.md), for keeping designs under
version control or writing them with other tools.

A design can also arrive as a **proposal**. An agent with a key, or a member
through the API, hands in a design with a reason instead of starting it. While
proposals wait, the Monitoring page shows **Proposals** with their number
beside **Create**. Every proposal in the list is a card laid out the same way:
its name; who proposed it (**Agent**, or the member by name) and when, whether
it starts a new monitor or replaces a running one, and whether it was tested on
history; then what it **Watches**,
the **Evidence** and the **Limits** its author gave, or the reason for a
proposal that came without them. **All** adds the proposals already accepted,
declined or withdrawn, each with who decided, when, and what they answered.

At the bottom of a card, **Start** offers **Start monitoring** and **Start in
shadow** for the design as it was proposed, and **Decline** turns the proposal
down with an optional note for its author. Both open at their button and
change nothing until you choose. **Review**, or the proposal's name, opens it
in the setup page with its name and readings filled in. The **Proposal** panel
beside the graph says where the proposal stands, who proposed it, what it
watches, why it is built this way, the evidence, the limits, and what else its
author wrote. Close the panel to see more of the graph, and open it again with
**Proposal** in the toolbar. It is a design like any other, so change it before
you start it if you wish. **Start monitoring**, or **Start in shadow** with
**Shadow run** ticked, starts the monitor and accepts the proposal;
**Decline** stands beside it. A proposal that replaces a running monitor says
so in the list and opens as a change to that monitor, with the steps that
differ from the running design marked on their cards. Members whose role cannot
manage monitors can read a proposal and cannot decide on it.

On a phone the same pages read one thing at a time. A card in the list shows
what the design watches, and **Evidence and limits** under it opens the rest.
An opened proposal has two tabs in place of the panel beside the graph:
**Proposal** is the brief as a page of its own, and **Design** is the graph
with its toolbar and settings. **Decline** and **Start monitoring** stay in a
bar at the bottom of the screen on both, and the templates are **Load** and
**Save** beside the breadcrumb.

A proposal can name the test on history its author ran. The test is of the
design as it was proposed: a test that ran an earlier version is refused when
the proposal is made. For members who may use the Dojo, **Open the test** in
the **Proposal** panel shows **Test on history** beside the graph, with that
test and who ran it first: when the design alarmed over the tested values, what
it scored and its figures. The values it ran on are chosen, so **Test again**
under the result runs the design as you have changed it on the same values and
puts the author's figures under yours. **See the run in the Dojo** opens the
same run among the Dojo's runs.

Read a graph from left to right. Each card names its step family (Input,
Prepare, Combine, Normalize, Reduce, Route, Transform, Detector, Calibration,
Detection rule or Evidence output), its title and its underlying operation; a
step that learns also says how (**Learns continuously**, **Fitted once** or
**Pretrained**), and a detector that learns nothing says **No training**; renaming a card helps explain its purpose while the operation name
remains visible. Below the title, a card summarizes the settings that differ from
their defaults, such as a scaling range, and a **Select features** card lists the
readings it keeps. Ports carry their data type as a colored dot, and connections
are solid directional links in the same color, without text labels. Once the graph
has been checked, a features output dot shows how many features leave it; hover
over the dot for their names. The canvas has no separate legend; type names appear
on hover, in the inspector and in accessible descriptions. Scores are
model-specific; the calibration step makes them comparable (**Calibrated
scores**).

**Add step** lists every step, grouped by family, with one line on what each
does and, for a step that learns, how it learns. Search by name, description or family; the arrow keys
move through the list, and Enter in the search box adds the first match. Drag a
step onto the canvas, or click it to add it beside the selected step without
changing connections. To put a step into an existing
connection, point at the connection, or select it, and choose **+**. The menu lists
only the steps that fit there; the new step is connected on both sides and takes
the connection's place in a merge's input order. Drawing a connection onto an
input that is already connected replaces its connection: the dot's hover text
names the connection it replaces, the canvas confirms the change and **Undo**
restores it. A step that learns can only feed a detector that learns the same
way; the check names a step that does not. A design has one
input, calibration step, detection rule and output, so the menu does not offer
them again; it links to the existing steps instead. A detector's settings offer
**Add another detector**: it adds a detector with the same model that reads the
same features and connects it to the calibration step, up to four detectors. Change its model or its input afterwards like any step's. **Monitor settings** opens the side panel and **Step settings** the drawer under the canvas.

**Step settings** name the step they belong to: its family in the card's
color, its title and one line on what it does. The arrows beside the count,
such as **2 of 6**, go to the step before and after in the order the data flows, the
count itself opens the list of all steps, and the canvas brings the step into
view. The pencil renames the step, as does a double click on its title; a step
with a title of its own keeps its operation's name underneath. **Step actions**
duplicates the step, switches it off, saves it as a block, disconnects it or
removes it.

On a wider screen, step settings open in a drawer along the bottom of the
canvas, with the step's head on one line and three columns below it:

- **Arrives** on the left: the connections into the step and the features
  that come in. It provides the same connection editing as the canvas on
  keyboards, listing compatible, cycle-free upstream choices.
- **Settings** in the middle: the model, method or rule and their values,
  side by side as far as the width allows. A setting offers **Use default**
  only once it differs from its default. **About** next to it explains the
  step: what it does in more words, what it takes and gives, and how it learns.
- **Leaves** on the right: where the output goes, the features that leave and
  the values of the last test.

Drag the handle at the top of the drawer to make it taller or shorter, or
focus it and use the arrow keys. The canvas keeps the chosen step in view
above the drawer, and the zoom controls stand on it. On a phone, step settings
open as a sheet with **Settings**, **Data** and **About** as tabs; **Data**
holds what arrives and what leaves, and its tab counts both, such as
**3 features → 12 features**.

A step chosen on the canvas opens at **Settings**. Going from step to step with
the arrows keeps the part that is open, so the data can be followed through the
design.

**Locate selected component** brings its card into a readable view and **Fit
entire graph** shows the whole graph. **Arrange** lays out the graph while
preserving processing order; the magnet button (**Snap to grid**) toggles grid
snapping. Undo and redo also work with Ctrl/Cmd+Z and Shift+Ctrl/Cmd+Z outside
text fields. Click empty canvas or press Escape to release a selection before
using Delete. An unsaved setup survives a reload of the same browser tab, and
**Reset** discards it.

A **block** keeps steps you use again. Right-click a step, long-press it or
press the menu key on it, and choose **Save as block**. The block holds that
step and the steps after it, one after another, up to the **Last step** you
choose, with their settings and titles. It ends before a detector and where
the steps branch or merge, and holds at most 16 steps. Saving a block changes
nothing in the design. Blocks are shared: every member sees them, and saving or
deleting one needs the permission to manage monitors.

Saved blocks are listed below the steps in **Add step**, in the **+** menu of a
connection and in a step's **Add after** menu. Adding a block copies its steps
into the design, connected to each other; on a connection they take the
connection's place like a single step. The copies are ordinary steps with no tie
to the block: changing them does not change the block, and deleting the block
changes no monitor or template. The steps keep the feature names they were saved
with, so the check names a feature the design already has. Before a detector, a
block's learned step moves to the counterpart that learns as that detector does,
as it would when the detector's model changes. A block that cannot be added
stays listed and says why, for example **Holds a step this version does not
offer.** **Manage templates** lists the blocks below the templates, where
**Delete** removes one. A block is not edited: save the changed steps under
another name and delete the old block.

A block can also **score**: its last step is a detector, often **Score from a
feature** after steps that compute the score. Agents save such blocks for steps
they invent, each with the Dojo study that tested it, and only with one: the
server checks that the study ran those steps in that order with those settings.
The block then says who saved it and what its test found, such as `Saved by
Claude. Tested: catches rising noise from ×2`. Added to a design, a scoring
block reads what arrives where it is added and scores beside the other
detectors, connected to the calibration step; the chain it was added at stays as
it was. A design combines at most four detectors, blocks included. An agent
deletes only the blocks it saved.

A click chooses one step and opens its settings. To choose several, hold Shift
and click each step, or hold Shift and drag a box over them; Ctrl or Cmd with a
click works as well, and Ctrl/Cmd+A chooses every step. No settings open for
several steps: **Step settings** names them instead, and each name leads to
that step. Chosen steps move together when one of them is dragged and are
removed together by Delete. Ctrl/Cmd+C copies them with their settings, titles
and the connections among them, Ctrl/Cmd+X cuts them, Ctrl/Cmd+V pastes them
under the pointer, or in the middle of the view when the pointer is elsewhere,
and Ctrl/Cmd+D duplicates them below the originals. Copies arrive chosen, on
the first free rows, and are not connected to the rest of the design. They
travel through the clipboard, so steps can be pasted into another design or
another browser window, also from a running monitor into a new one. A design
keeps one input, calibration step, detection rule and output and adds detectors
from a detector's settings, so a paste leaves such a step out and says so.
Right-click a step, or hold a finger on it, for the same commands with their
keys; the menu of a step chosen with others answers for all of them, and
right-clicking empty canvas offers **Paste** after a copy in the same window.
Text fields keep these keys for their own text.

A step that changes features can be switched off without removing it: choose
**Switch off** in its menu, or press Ctrl/Cmd+B while it is chosen. The card
stays in its place with its connections and reads **Switched off**. Features
pass through it unchanged, so the design runs as if the step were not there,
and the steps after it no longer receive a feature it added. Its settings are
kept: **Switch on**, in the menu or in the step's settings, or Ctrl/Cmd+B
again, brings the step back as it was. With several steps chosen, the key
switches off those that are on, and switches them on once none of them is. The
input, detectors, calibration, the detection rule, the output and steps that
combine features cannot be switched off. A copy of a switched-off step is
switched off as well.

A note says why a design is built the way it is. Press **N** to start one
where the pointer is, or choose **Add a note** in the menu of empty canvas.
Enter starts a new line; Ctrl/Cmd+Enter or a click elsewhere keeps the note,
and Escape gives it up. A note is as wide as a card and grows with its text.
Drag it to move it, double-click it to change it, and remove it with Delete
while it is in focus or from its menu. Notes belong to the design: they are
saved with it and with a template, they travel in a design file, and
**Arrange** keeps each beside the card it stood nearest to. They have no
effect on what the design computes.

The canvas has keys of its own while it is in focus: click it, or move into it
with Tab. **A** opens the list of steps where the pointer is, and so does a
double-click on empty canvas; type to search and press Enter to add the first
match. **1** shows the whole graph, **0** returns to readable size, and **+**
and **−** zoom. Zooming out stops at a quarter of full size, or further out
where a large graph needs it to be seen whole. **?** or the keyboard button
beside the zoom buttons lists every key and gesture.

Every edit is checked shortly after it is made. The status chip beside the
panel buttons shows the result: **Valid** with the time until the first alarm
can come, or the number of issues. Open it to list the issues; selecting one
opens that step. When a check cannot reach the server, the chip shows **Not
checked** and offers **Check again**.

**Test** opens **Test on history** beside the canvas, for members who may use
the Dojo. It runs the design as it stands over recorded values in time order,
with the same alignment, learning and scoring as a live monitor; nothing
reaches Monitoring or Reporting. **Values** offers the last 24 hours, 7 days or
30 days recorded by the readings chosen in the Input step, and every Dojo
dataset. A window is copied into a new Dojo dataset first, named after the
entity; later tests run on that copy, so their results compare. On a dataset
that was not copied from these readings, **Inputs** asks which series feeds
which input. **Run test** needs a design the check accepts and a reading or a
series for every input. A test keeps running while you edit a step or close the
panel: the **Test** button fills a line along its lower edge, and a notice says
when the test has finished.

The result starts with a strip over the time span of the values: the time the
design spent learning is hatched, every alarm is a red line and every label a band,
outlined where the design missed it. Under the strip, over the same span, is
what the design scored: each stretch of time is a bar from its lowest to its
highest score, the boundary is a dashed line, and a stretch that alarmed is drawn
in red, so it shows how far above the boundary an alarm went and
how close the rest came. A design that alarms on conformal p-values has no
boundary; its p-values are drawn rarer upward, and an alarm follows a run of
rare values, not a single one. The numbers at the left edge are the values at
the top and the bottom of the chart; a score far above the boundary is cut off
at the top so the rest stays readable. Below are the alarms and alarms per day,
how long the design learned and how long it was scored. Alarms that follow one
another count once. Where the dataset has labels, the result shows how many of
them the design detected, the median delay and the false alarms outside the
labels instead. **Test again** after a change puts the figure of the test
before under each figure that differs, and the result says when the design has
changed since. A design that was still learning when the values ended has
nothing scored; test on a longer window or shorten the learning. **Open in the
Dojo** leads to the dataset, to mark known faults there, and **Compare runs in
the Dojo** to its comparison once it has labels.

A test also keeps what 12 to 23 of its observations looked like at every step,
spread from the first result to the last. **Values in the last test**, folded
under what leaves the step in **Step settings**, shows one of them: the features
that went into the step under **In** and the features that came out under
**Out**, at most the first eight of each. A detector gives one value, and the
detection rule says whether it alarmed; the calibration step shows the rule's
values, because the rule runs it. The latest observation comes first, since the
design has learned the most by then, and the arrows step to earlier and later
ones. Where a step gave nothing, it says why: it was still collecting values, it
waited for a step before it, a Gate held the observation back, or the design
was still learning. The fold and the observation stay as you select another
step, so one set of readings can be followed from the Input to the detection
rule. The values are those of the design as it was tested; after a change the
panel says so, and a step added since has none until the next test.

A design has no strategy to choose. Three settings decide how it detects:

- **Detector model**, in a detector's settings, lists the models by how they
  learn: **Learns continuously**, **Fitted once**, **Pretrained** or **No
  training**. Detectors that learn in different ways can run in one design. Choosing a model that
  learns differently moves the learned steps only that detector reads to their
  counterparts, such as **Standard scaling** to **Online standard scaling**,
  and they keep the settings both versions share.
- **Calibration method**, in the calibration step's settings, decides how scores
  become alarms. **Fixed split** ranks every later score against a calibration
  window that then stays as it is. The other methods keep moving a boundary as
  scores arrive, so they follow data that drifts. Each method says what it
  holds: **Exact while data stays alike**, **Long-run alarm rate** (over a long
  run the share of scores above the boundary approaches the **Target alarm
  rate**) or **No guarantee**. That share counts every score above the
  boundary, anomalies included, so it is not a false alarm rate.
- **Detection rule** follows the other two, and the picker marks the rules that
  do not fit the design. A method that adapts alarms by the **Exceedance rule**,
  once **Exceedances in a row** scores are above the boundary; more than one
  ignores short spikes. Under the fixed split, detectors that are all fitted
  once alarm with the **Conformal alarm policy**, and a design with a detector
  that learns continuously, a pretrained one or a rule detector alarms on the
  **Calibrated score threshold**.

The **Rule detector** learns nothing: the value of the one feature it reads is
its score, and a higher value counts as more anomalous. A step before it states
the rule. A **Formula** such as `if(temperature > 80, 1, 0)` is a hard limit,
and one such as `abs(power - voltage * current)` scores how far a reading is
from what it should be. Set the formula's **Result** to **Replace features**,
or add **Select features**, so that one feature arrives. The score then takes
the path of a learned detector's: the calibration step ranks it, the detection
rule alarms on it, and the alarm is recorded and reviewed like any other. Under
the **Fixed split**, a flag that stays 0 through calibration alarms whenever it
is 1. A rule detector reads only steps that do not learn, runs beside other
detectors, and does not run under the **Conformal alarm policy**. A design
whose detectors are all rule detectors has no learning window: calibration
starts with its first observation, and **Monitor settings** ask only for
**Calibration observations**. The form-based setup has no step to state a rule
in, so it does not offer the Rule detector.

A pretrained forecaster, such as the **Timestral forecaster**, does not carry
its model: the weights live in the deployment's forecast service. The step's
settings list every checkpoint under **Model weights** with its size and state:
**Ready**, **Not downloaded**, **Downloading** with its progress, or **Download
failed** with the reason. **Download** fetches a checkpoint before a monitor
needs it, and **Try again** repeats a failed download; both need the permission
to manage monitors. A monitor that starts before its checkpoint is ready scores
nothing until the download ends, and its coverage shows the values it lost.
Where the deployment has no forecast service, the step is greyed out in **Add
step** with that reason and cannot be chosen as a detector model.

When a change also moves steps or the detection rule, a notice says what
changed, and **Undo** reverses all of it.
**Monitor settings** open with **Alarms while nothing is wrong**: how many
scores may lie above the boundary per hour, day or week while the machine is
healthy. Each of them is a false alarm. The design keeps this as the alarm rate
of its calibration step or, under the **Fixed split**, as the quantile of the
**Calibrated score threshold**. The calibration step shows it and links here;
it is set only in Monitor settings. The count follows from how often the chosen
readings arrive; until they report that, it reads as one score in so many. With
**Exceedances in a row** above 1, alarms come less often. The text under the
setting says what a lasting problem does: a calibration step that adapts learns
from it and soon stops alarming, while the fixed split keeps alarming. Under
the fixed split the threshold cannot lie above the largest calibration score,
so the budget goes no lower than one score in **Calibration observations** plus
one. A design that alarms by the **Conformal alarm policy** has no share of
scores to set and shows no budget.

Under a calibration step that adapts, **Calibration** sets how long the monitor
watches before it alarms, and how many of the latest scores the boundary ranks
each new one against. **Automatic** sizes it from the alarm rate: enough for
about five scores above the boundary, so the rate it keeps is steady. One alarm
an hour then calibrates for 5 hours, one a day for 5 days, at any reading rate.
**Custom** takes a number of observations and shows how long they take. Either
way the window needs room for two scores above the boundary, or one spike
becomes the boundary, and room for as many as **Exceedances in a row** counts,
or the boundary follows a lasting change before the alarm fires. Several
detectors combined by max need that much for each. A custom window shorter than
that says how long it has to be, and offers to use that length or to allow as
many alarms as the window can keep. The design does not run until one is
chosen.

**ACI** moves the rate it aims at by its **Step size** after every score. A
step larger than the room between the alarm rate and what the window can tell
apart makes the boundary the largest score seen after a single alarm, and the
monitor misses smaller problems for up to one score in the alarm rate. The step
size is then marked, with the largest one that avoids it. Its default, 0.001,
suits the default alarm rate of 0.01.

**Shadow run**, under the budget, starts the monitor in shadow. A shadow
monitor learns, calibrates and scores like any other and raises no alarm. Each
alarm it would have raised is kept as **muted** evidence, an open dot on the
monitor's chart, and none is listed or sent. The start button then reads
**Start in shadow**, the monitor list shows **Shadow** where a monitor that
raises alarms shows **Watching**, and the monitor's page says that it runs in
shadow. Use it to see how often a new design would alarm on live readings
before anyone is alerted. To take the monitor live, choose **Take live** on its
**Overview**: its update opens with **Shadow run** already cleared and the
notice above the canvas reading **Goes live**; choose **Update monitoring**. Like every update this
replaces the monitor, so it learns anew before its first alarm. A shadow
monitor holds its readings like any other, and a reading belongs to one
monitor, so a shadow run cannot stand beside a live monitor on the same
readings. To judge a change to a running monitor, test the design on recorded
history instead.

**Don't learn from alarms (experimental)**, in **Monitor settings** of a design
whose detectors keep learning, stops them from learning a score above the
boundary, so a fault that lasts does not become their normal and stop
alarming. A change that keeps crossing for **Crossings in a row before a change
counts as normal** (at most 100,000) is learned from its first held value,
then onwards until a score falls back below the boundary; it starts at the
calibration window's length. On readings whose normal level drifts, detectors
that stop learning fall behind and can alarm on most values, so no template
uses it and it is off unless you tick it. Prepare steps, a calibration step
that adapts and detectors fitted once are not affected. Test both choices in the
Dojo: its comparison shows how much each run did not learn and how often it
alarms after a fault ends.

In **Monitor settings**, **Before the first anomaly** shows the observations Prepare steps need first, then
the learning and calibration phases. Once every chosen reading reports how often it arrives, it also
shows durations. The most frequent reading paces observations, because each
observation uses the latest value of every other reading.

To keep features raw, branch from **Aligned inputs** and select the required
features. **Pass through** preserves the values at its input. **Merge features**
combines columns from the same aligned observation in the explicit input order;
rename colliding feature names before combining branches. A card title changes
presentation only; the **Rename features** component changes execution.

Scaling and projection steps use every feature that reaches them until **Applies
to** narrows them; unchecked features pass through unchanged and keep their place.
**Result** decides where the output goes. A scaler replaces the values it uses, or
with **Add new features** keeps them and adds copies named with a suffix, such as
`dc_voltage_std`. A projection replaces the features it uses with its components,
or with **Keep features** keeps every feature and adds the components. Added
features follow the untouched ones, in the order of **Applies to**. The card lists
the features a step uses, or the ones it adds. A chosen feature that no longer
arrives stays listed as *not available here* until it is unchecked, and a suffix
that repeats an existing name is refused; both stop **Start monitoring**. One
scoped step computes the same values as a branch of **Select features**, the step
and **Merge features**.

**Prepare** steps clean and derive features before anything learns. They run once
per observation, in arrival order, and compute the same values however the
detectors learn; a detector fitted once keeps them running while it trains, so
their windows never restart.

- **Smooth** averages recent values: exponentially, over a rolling window, or
  by a **Time constant** in seconds. A time constant weighs values by the time
  since they were measured, so readings every second and every ten seconds are
  smoothed alike: a lasting change shows to 63% after one time constant and to
  95% after three, however many observations arrive meanwhile.
- **Despike** replaces a value further than **Threshold** robust deviations from
  the median of its window with that median. The detector then sees the median in
  place of the spike; the evidence keeps the raw reading.
- **Change** adds the difference or percent change since **Lag** observations
  back, or the value from then.
- **CUSUM** adds how far values have drifted from their usual level, summed
  over observations, so a small shift that lasts stands out where a detector
  of single values misses it. It learns the level and spread over its
  **Window** first; a value adds its distance in spreads less **Slack**, and
  the sum never falls below 0, upward or downward. While the sum is high the
  level holds, so the shift is not learned away before it shows. Past
  **Reset at** the sum starts over at the new level, so one lasting shift is
  one rise. With the defaults noise alone passes Reset at roughly once every
  few hundred observations.
- **Deseason** takes out the usual level at this time of day, or of the week
  where weekdays and weekends differ, so a detector sees what is unusual for
  the time rather than the daily rhythm. It learns one level per **Slot** of
  the cycle, such as each hour, on the clock of its **Time zone**, remembers
  about **Memory in cycles** cycles of it, and lets one unusual day barely
  move it. It has output once a whole cycle has passed. The reading's profile
  says whether a reading has a daily or weekly cycle. Tick **Take out the
  trend too** for a reading that also drifts up or down, as STL does: the
  step then follows a slow trend over about one cycle and takes out both.
  For a reading with both a daily and a weekly pattern, chain two Deseason
  steps: a daily one with **Result** Replace, then a weekly one on its output
  with longer slots, such as 6 hours. Put the trend on only one of them.
- **Rolling statistic** adds the mean, median, minimum, maximum, standard
  deviation, range, sum, quantile, interquartile range (IQR), median absolute
  deviation (MAD), or fitted slope of the last **Window** values. Quantiles use
  linear interpolation; MAD is unscaled. Slope measures change per observation,
  not per second. Six more statistics place the latest value in its window or
  describe the window's shape:
  - **zscore** is the latest value's distance from the window's mean in
    standard deviations, and **robust_zscore** its distance from the median in
    scaled MADs, which a few outliers in the window do not stretch. Where more
    than half of the window holds one value, the mean absolute deviation
    stands in for the MAD.
  - **rank** runs from 0, the lowest value of the window, to 1, the highest;
    equal values count half.
  - **rms** is the root mean square, the usual size of a signal that swings
    around 0.
  - **skewness** is positive when the window has a tail of high values, and
    **kurtosis** is positive when it has heavier tails than a normal
    distribution.

  A window that holds one value throughout has no spread: its scores, skewness
  and kurtosis are 0 and its rank is 0.5.
- **Accumulate** adds a running total, minimum, maximum or count. It starts
  with the first observation reaching the step, continues across checkpoint
  recovery, and starts over in a new run. A total of a 0/1 feature counts its
  true values, and **count** numbers the observations themselves from 1.
  **Reset when** takes a condition over the features that arrive, such as
  `dc_current < 1`: each observation where it holds starts over and is the
  first of the new accumulation, so a count reads 1 there. With it, a total
  becomes the energy of one charging session and a count the observations
  since the last door opening. Without a reset a total keeps growing, so a
  detector that learned its early values soon sees only values it never met.
  Before such a total reaches a detector, take its **Change** or a **Rolling
  statistic**, or compare it in a Condition.
- **Hold** keeps each value from the last observation where **Update when**
  held, such as `valid == 1` to carry the last valid measurement through the
  observations in between. The first observation is always taken, so the step
  has a value from the start.
- **Rolling relation** compares each feature with the one chosen under
  **Against** over the last **Window** observations, at least 3: their
  **correlation** from -1 to 1, their **covariance**, the **slope** of the
  feature per unit of the other one, or the **residual**, how far the latest
  value lies from the line fitted through the window. The correlation of a
  current with the power it should drive stays near 1 until something comes
  loose. **Applies to** starts with every other feature. A window where either
  feature keeps one value has no direction: correlation, covariance and slope
  are 0, and the residual is the latest value's distance from the window's
  mean.
- **Math** takes a logarithm, square root, absolute value or square, or computes
  scale × x + offset.
- **Range check** clips values to **Low** and **High**, or skips observations
  outside them.
- **Time features** adds features of the time each observation was measured
  at, whichever are switched on:
  - **Seconds since the previous observation** adds `dt`. With it a formula
    turns a difference into a rate, `dc_current_diff1 / dt`, and a power into
    energy, `power * dt` under **Accumulate**. `dt` is always above 0, so
    dividing by it skips nothing. The first observation has none before it,
    so the step is ready after two.
  - **Hour of day** adds `hour`, from 0 at midnight up to 24 with minutes as a
    fraction, and **Day of week** adds `weekday`, 1 for Monday to 7 for Sunday.
  - **Daily cycle** adds `hour_sin` and `hour_cos`, and **Weekly cycle**
    `weekday_sin` and `weekday_cos`. They place the time on a circle, where
    23:59 lies next to 0:00 and Sunday night next to Monday morning, so a
    detector sees them as neighbours.

  The hour and the weekday follow **Time zone**, such as `Europe/Berlin`, with
  its daylight saving time, so a pattern that follows working hours stays in
  place all year. Left empty it is UTC. The step has no **Applies to**: it
  keeps the features that arrive and adds its own, and a name that already
  arrives has to be renamed first.

Prepare steps use **Applies to**, **Result** and **Suffix** like scaling steps.
**Change**, **Rolling statistic**, **Accumulate**, **Hold** and **Rolling
relation** add features by default, such as `dc_voltage_diff1`,
`dc_voltage_mean60`, `dc_voltage_total`, `dc_voltage_held` and
`dc_voltage_corr60`; the others replace values. A count is named
`dc_voltage_count`, and a covariance, slope or residual over 60 observations
ends in `cov60`, `beta60` or `resid60`. A **Smooth** by a time constant of 60
seconds adds `dc_voltage_smooth60s`.
A rolling quantile is named after its quantile as a percentage, so the 0.1 and
0.9 quantiles of 60 values sit side by side as `dc_voltage_q10_60` and
`dc_voltage_q90_60`. A step
with a window has its first value once the window is full, and steps in a chain
add up: **Smooth** over 10 followed by **Change** over 1 has its first value at
the 11th observation, and its settings say **Ready after 11 observations**.
**Before the first anomaly** counts those observations as
**Preparing**; meanwhile the monitor shows how many observations are prepared,
and nothing learns. A window holds at most 3,600 values per feature,
and a design's Prepare windows hold at most 50,000 values in all. A **Rolling
relation** keeps two windows per feature, its own and one of the feature it is
compared with.

**Time features** and **Smooth** by time constant read the observation's time,
as [Observation time and alignment](#observation-time-and-alignment) defines
it, never the moment it happened to be processed, so a Dojo replay of recorded
data computes the same values as the live monitor did. The time between two
observations counts from the previous observation the step used: one that was
skipped, or that a **Gate** before the step held back, is not counted, so the
next `dt` spans it.

An observation a Prepare step cannot use is skipped as a whole: a logarithm or
root outside its domain, a percent change from zero, a result too large to
represent, a value outside a skipping **Range check**, or an observation that
is not later than the previous one at a step that reads time. Skipping changes no
step's state, nothing learns from the observation, and it counts as a coverage
gap. The step's diagnostics count skipped observations by reason. Evidence
always records the raw readings. Learned steps and the detector skip an
observation the same way when it fails them without changing what they learned,
such as a value the detector cannot score. Only a failure that can leave learned
state uncertain, such as the detector failing while it learns, stops the monitor.

**Combine** steps compute one feature from several, usually after the features
were prepared one by one. They run in the Prepare stage as well and have their
value from the first observation.

- **Aggregate** computes the mean, sum, minimum, maximum, standard deviation or
  range across the features in **Applies to**, at least two of them.
- **Formula** computes a feature from the features that arrive, such as
  `dc_voltage * dc_current`. It knows `+ - * / ^`, parentheses, and `abs`,
  `sqrt`, `log`, `log1p`, `exp`, `min`, `max` and `clip(value, low, high)`. A name
  with other characters goes between backticks, such as `` `dc-voltage` ``; the
  buttons below the formula insert the features that arrive.

`if(condition, when_true, when_false)` chooses a numeric value. Only the selected
branch is evaluated, so `if(dc_current != 0, power / dc_current, 0)` can handle
zero current without skipping the observation. Conditions use comparisons and
`and`, `or`, `not`; conditional formulas can be nested. Guard a division, a
logarithm or a square root on the feature itself, as above: the check follows a
comparison of the feature with a number, not a flag computed from it, so
`if(running == 1, power / dc_current, 0)` still warns that a current of 0 is
skipped.

More functions round, wrap and combine values:

| Function | Result |
| --- | --- |
| `round(x)`, `floor(x)`, `ceil(x)` | The nearest, next lower or next higher whole number. A half rounds away from 0, so `round(2.5)` is 3. For two decimals, write `round(x * 100) / 100`. |
| `sign(x)` | -1, 0 or 1. |
| `mod(x, divisor)` | The remainder, with the divisor's sign: `mod(hour - 1, 24)` is 23 at hour 0. A divisor of 0 skips the observation. |
| `mean(a, b, …)`, `sum(a, b, …)` | The mean or the sum of two or more values. |
| `hypot(a, b, …)` | The length of a vector, `sqrt(a^2 + b^2 + …)`. |
| `sin(x)`, `cos(x)`, `atan2(y, x)` | Angles in radians. `pi()` is π, so `sin(2 * pi() * hour / 24)` turns an hour of the day into a smooth daily cycle. |

Both keep the features they use and add the result, named by **Name**, or
`formula` and the function's name, such as `mean`, when it is empty. A second
Formula or Aggregate that would compute a name an earlier one already uses
starts with its own, such as `formula_2` or `mean_2`. **Replace
features** removes the features they use instead.

Three more Combine steps provide small building blocks for later calculations:

- **Constant** adds a named value to every observation, such as `limit = 80`.
  Downstream formulas and conditions can reuse that feature. A detector learns
  nothing from a value that never changes, so the check warns when one reaches
  a detector or a scaling step; leave it out with **Select features** once the
  formulas have used it.
- **Condition** adds a numeric flag: 1 when its condition holds, 0 otherwise.
  It keeps every observation. For example, `temperature > limit` can feed a
  three-observation rolling sum, then another Condition checking whether that
  sum is at least two. Use `flag == 1` to combine flags in further conditions.
- **Set feature** computes a named feature, replacing it in its existing position
  if present or adding it if new. Other features remain unchanged. For example,
  set `current` to `if(running == 1, current, 0)` while preserving voltage and
  temperature. Unlike Formula's **Replace features**, it replaces only the named
  feature, even when the expression reads several inputs.

Constant and Condition require a free output name. Set feature explicitly allows
replacement, and a name it adds uses letters, digits and underscores like any
computed name. A Set feature that reads the feature it replaces continues it:
**Features** keeps the reading and the earlier steps on its trail. The check
warns about a Condition that is always or never true, and about a Set feature
that reads no feature. These steps run before learned scaling and projection,
like Formula.

**Calculate** computes several named features in one step, one per line:

```text
# Electrical power and how much of the limit it uses
power = dc_voltage * dc_current
share = power / 11000
dc_current = if(dc_current < 0.05, 0, dc_current)
```

Each line is `name = formula`, and a line reads the features that arrive and
the names written above it, so `share` can use `power`. A name that already
arrives is replaced in its place, like **Set feature**; a new name is added
after the others. Lines that start with `#` are notes, and a step holds up to
32 formulas. A problem names its line, such as *Line 3: Unknown feature powr
at character 9*, and **Use** fixes it in that line. Suggestions list the names
written above the line being typed. The check warns per line about values that
will be skipped, like it does for a Formula.

**For each feature** runs one Formula once per feature chosen under **For
each**, with `x` standing for that feature, so `x / i_mean - 1` on `L1`, `L2`
and `L3` computes three relative deviations in one step. Every result is
computed from the observation as it arrives. **Add new features** keeps the
features and adds `<feature>_<suffix>`, such as `L1_dev`, named by **Suffix**,
or `L1_formula` when it is empty; **Replace values** puts each result in place
of its feature. `x` means nothing in a Formula that computes one feature, and a
formula for each feature that never reads `x` gives every feature the same
value, which the check warns about. [Monitor three phases together](phase-monitoring.md)
walks through it. A formula that cannot be read
says where, such as *The expression ends too early at character 12*, and an
unknown feature or function suggests the closest one, which **Use** puts in its
place. While you type, suggestions list the features that arrive and the
functions, and in a condition `and`, `or` and `not`: the arrow keys choose, Enter
or Tab inserts, and Escape closes the list. **Range** below a formula shows the
values its result can take. When an earlier step
limits a feature's range, such as a **Range check**, the check knows the range of
the result too and warns about values that will be skipped, such as a division by
a feature that can be 0 or the logarithm of one that can be negative. When every
observation would be skipped, it is an error.

A **Gate** lets only the observations where its **Condition** holds go on, such
as `dc_current > 1` to monitor a charger only while it charges. Compare with
`<`, `<=`, `>`, `>=`, `==` and `!=`, and join comparisons with `and`, `or` and
`not`. The observations it holds back are recorded, but nothing learns from them
or scores them, and they are not coverage gaps. Steps before the Gate still see
them; steps after it do not, so their windows fill only with observations that
pass. The Prepare summary counts held-back observations, and the Gate's
diagnostics read **Held back** while its condition does not hold. A condition
that is never true is an error, and one that is always true a warning. **Before
the first alarm** and **Ready after** then say *at least*, because the
observations a Gate holds back do not count.

A **Mute alarms** step raises no alarm while its condition holds, such as
`speed < 100` while a machine runs up. Unlike a Gate it lets every observation
through: the steps after it, the detectors and the calibration learn and score
as usual, so the charts keep their line and the detector keeps following the
process. Only the alarm is held back. An alarm that would have been raised is
kept as **muted**: the monitor's chart shows it as an open dot where a raised
alarm is a filled one, hover reads **Alarm: muted**, and no alarm is listed for
it. When the condition stops holding and the alarm still stands, it is raised
then. The Prepare summary counts the observations scored with alarms muted, and
the step's diagnostics say when its condition holds. A condition that is always
true is an error, because no alarm would ever be raised, and one that is never
true a warning. In a Dojo run a muted observation counts as no alarm. Choose a
Gate when the detector should not learn from the readings at all, such as a
standstill, and Mute alarms when it should and only the alarms would be noise.

A step that chooses features, such as **Select features** or **Applies to**,
lists the features that arrive once the check has worked them out. When an
earlier step has an error, the check cannot, and the step names the earlier one
and its problem instead, with **Go to** to open it.

**Features** beside **Graph** lists the features the detector receives, one row
each: the reading it comes from, the steps that change it on the way, and the
name the detector sees. Features made from several, such as a formula's result,
follow the readings, and the Gates and Mute alarms steps sit above the rows
because they decide for every feature at once. **Raw** means no step changes the feature, and
selecting a step opens its settings. **+** in a row adds a step for that feature
alone: a Prepare or Combine step goes in before anything learns, and a learned
step just before the detector. A feature that a learned step makes, such as a
projection's component, takes no Prepare step, and the menu says why. The view
follows the latest check, so it waits while an edit is checked. With several
detectors, a switch above the rows chooses whose features it lists, starting
with the selected detector. A Prepare step runs before anything learns, so when
its place is on a path several detectors share, the row's menu names the other
detectors it also changes.

**Robust scaling** centers each feature on its median and divides by its
interquartile range, so occasional spikes shift it less than standard scaling.
The static step learns them from the training window. **Online robust scaling**
uses a window of recent observations per feature, 256 by default, and is ready
after **Min Samples** observations.

**Expected value** compares one feature with what the other features imply.
Choose the **Target**, such as a pump's current, and under **Expected from** the
features it follows, such as flow and pressure; left as it is, every other
feature counts. The step fits the target as a weighted sum of those features and
a constant and gives the residual, the target minus the expected value. The
residual is named after the target, such as `current_residual`, unless **Name**
says otherwise. A detector on the residual reacts to a current that no longer
fits the flow, also while each reading alone looks normal. **Result** replaces
the target and the features it is expected from with the residual, or with
**Keep features** adds it to them. The static step fits once on the training
window, which has to hold more observations than the fit has weights. **Online
expected value** updates the fit with every observation and scores each one
against the fit before it. **Forgetting** below 1 lets earlier observations fade,
so the fit follows slow drift; keep 1 for readings that rest for long, because a
fit that forgets while nothing varies becomes unstable. A relation that is not a
straight line needs its curve as a feature first, such as a **Formula** for the
square of the flow.

Unchecking readings in **Readings to monitor** changes the input slots and
bindings together; a monitor accepts up to 100 readings. Each reading's feature
is named after its label, such as `dc_voltage` for *DC Voltage*; a repeated label
continues with `_2`, `_3` and so on. Saved templates keep their own input names.
**Start monitoring** opens the Input step when a reading is still missing. Every slot binds a
distinct numeric reading on one entity. Labels are cosmetic; expected units
require an exact match, and unknown units remain unknown.

**Start monitoring** validates the graph and starts the monitor through the same
preflight, reading claims, capacity checks and worker heartbeat as every other
start. While it starts, an overlay covers the graph and settings with the current
step (Check, Start, Connect, and Stop previous for an update). It stays across
navigation and reload: **Recover start request** resumes an uncertain request,
**Cancel** stops it, and a failed start names the problem and offers **Back to
setup**; an issue in the list opens the step it concerns. A rejected request keeps
the setup editable.

A running monitor always displays its bound, immutable execution. Its
arrangement can be saved independently. The live inspector shows one coherent
sampled observation, separates score and post-learning passes, and marks nodes
that did not execute. Snapshot age is visible; fresh diagnostics do not imply
persisted evidence is current. Static training appears as a batch summary.
**Run timeline**, under a pipeline monitor, lists what its run went through,
newest first: each setup step, when the worker started or resumed from saved
state, each stage with the time spent in the previous one, the alarm threshold and
training sizes once learning ends, coverage losses, crashes the cluster recorded
(an out-of-memory kill is named as such) and how the run ended. A failed run opens
it with the final error. The timeline and the run's last status stay after the
monitor is removed. Runs started before this release have none.

Configuration issues and sampled runtime state have separate badges. When the
policy combines detectors, selecting it lists each detector's score and surprise
for the sampled observation, and a selected detector shows its surprise beside
its score. A chart's tooltip lists the same for each evidence row.

**Edit monitor** opens the running definition, layout and bindings. A note
above the graph explains the interruption and fresh learning, and **Update
monitoring** replaces the monitor through the same preflight and handoff. Both sets of readings stay
reserved during preflight and handoff, and a failed preflight leaves the
predecessor running. After retirement, cancellation or failure does not silently
revive it. History remains inspectable after a monitor is removed. Older library,
revision and in-flight activation links still open.

While you change a monitor, the graph is compared with the design that runs.
The card of a step the running design lacks is marked **New**, and the card of
a step it holds differently is marked **Changed**. Step settings say what
changed, such as "Factor 5, was 3" or "Switched off". The note above the graph
counts both, names the steps that went, and says what else differs: the inputs
and how many observations the design learns from. A step that only has a new
step in front of it is not marked, because the new step is the change. A
proposal that replaces a monitor is compared the same way, so a review starts
at the marked cards.

Static preprocessing fits only the training window and stays frozen. Adaptive
preprocessing initializes before downstream learning; its warm-up counter counts
successful detector updates. PCA has separate centered batch and uncentered
incremental implementations. Changing online preprocessing does not transform
historical geometry already retained by the detector.

## Adaptive model selection

Adaptive monitoring uses the Aberrant release pinned by RADAR. Models are grouped by the library's
algorithm family and filtered by the number of features after preprocessing.
The original 24 numeric detectors remain available; scalar and multivariate
rolling matrix profiles add detection of unusual sequences across one or multiple
channels. Graph-event detectors and score-policy wrappers are excluded.

Warm-up and calibration are separate. The requested warm-up must satisfy the
selected model's minimum history and PCA initialization, when enabled. RADAR
validates these requirements before consuming telemetry. Calibration continues
to score before learning, freezes the higher empirical quantile, and monitoring
learns every valid observation, including anomalies.

Half-Space Trees requires features in `[0, 1]`. Selecting it chooses min-max
scaling to this range and removes projections. Values beyond previously seen
extremes are clipped before scoring. Without scaling, values outside `[0, 1]`
are rejected. The UI warns when a model has growing memory requirements.

Matrix-profile subsequences count aligned observations, not elapsed seconds.
Use consistently sampled telemetry: alignment combines the latest value of
every reading but does not resample them onto a uniform clock. Normalized profiles
compare shape independently of per-channel level and amplitude; disable
normalization when those changes should contribute to the score, taking care
that channels with larger units can dominate raw distances.

KNN keeps the latest `window_size` values and scores a new value by its `k`
nearest neighbors among them, so `k` can be at most `window_size`. Monitors
saved before Aberrant 2.0 do not start again: their model IDs and settings
changed, so create them again.

## Stop and cleanup workflow

1. Open **Monitoring** at `/` and select the monitor.
2. Choose **Stop and remove monitor** (or **Remove monitor** once it has stopped).
   Check **Also erase its results and anomalies now** to erase them at once.
3. Confirm that the monitor is absent from the monitor list and that its readings are available again.

A removed monitor keeps its results and anomalies. The charts of its readings no
longer show them, and anomalies stay in Reporting. The **Ended** filter of the
monitor list shows it, with its results on **Evidence** and its design on
**Pipeline**. A monitor replaced by an update lives on in the new one and is not
listed. Once you are done investigating, choose **Erase its data** in the
monitor's menu. It says how many results and anomalies it erases, including
those of the runs the monitor replaced, before it erases them. Retention
removes them anyway once they are older than the retention period.

With the default `ephemeral` lifecycle, TACTIC also cleans up managed workloads when it restarts.

## Operational checks

```bash
curl --fail http://localhost:8000/v1/monitors
curl --fail http://localhost:8000/v1/detectors
curl --fail "http://localhost:8000/v1/evidence?reading_id=<reading-id>"
curl --fail http://localhost:8000/v1/alarms/count
```

## Failure modes

| Symptom | Likely cause | Action |
| --- | --- | --- |
| Start fails with a validation error | Invalid model parameters or sensors already claimed | Retry with defaults and check active monitors |
| Monitor runs but evidence is empty | No MQTT data flow or warm-up/calibration is incomplete | Verify the topic stream and allow the initial window to complete |
| Monitor disappears after a restart | Ephemeral lifecycle is configured | Use `TACTIC_RADAR_WORKLOAD_LIFECYCLE=persistent` only when persistence is required |
| Model endpoint fails | TACTIC is unreachable | Check TACTIC `/ready` and its logs |
| A pipeline monitor failed or keeps restarting | A node failed, the worker ran out of memory, or the database refused its writes | Open **Run timeline**; in production, search Grafana for its `service_id` (see [Production](../operations/production.md#logs-and-grafana)) |
| Evidence exists but no anomalies appear | Current observations have not crossed the detector threshold | Inspect evidence before changing model parameters |

## Telemetry persistence during outages

The MQTT proxy uses one database worker and a bounded pending batch. Database
failures retain the active batch for retry and apply backpressure to ingestion.
Shutdown attempts to drain the buffers within the configured deadline and logs
unwritten records if it cannot. These buffers are in memory, not a durable spool;
forced termination does not guarantee delivery.

## Observation time and alignment

RADAR uses a payload's `timestamp` as observation time, falling back to MQTT
receipt time when it is absent. Readings arrive on their own topics, at their
own rates and at their own moments, and an observation is formed from the
latest value of every reading:

- RADAR learns each reading's usual interval from its own arrivals. Its last
  value stays usable for `hold_intervals` of those intervals (3 by default) and
  never for less than `minimum_hold_seconds` (30 by default). A reading reported
  once a minute is therefore usable for three minutes, one reported every second
  for 30 seconds.
- An observation forms as soon as every reading has a new value. It waits for a
  reading only while that reading is due before the arriving reading's next
  value; otherwise it uses the reading's last value. The most frequent reading
  therefore paces observations.
- An observation that would use a value older than its reading's limit is
  dropped and counted as a `stale_reading` coverage gap, and the monitor names
  the stale input.
- A reading that has arrived only once has no interval yet. It is waited for
  and never held, so a monitor starts with fresh values only.

RADAR rejects nonfinite times, times
more than `future_tolerance_seconds` (5 by default) ahead of the worker, and
duplicate or regressing timestamps for the same reading. A value that reaches
the monitor late, such as one the collector stored after a stall, still counts
with its own time. Rejected inputs are
counted as coverage gaps and cannot refresh valid-input activity or advance the
detector. Without a source timestamp or event identity, distinct deliveries
cannot be deduplicated reliably.

Pipeline steps that read time, **Time features** and **Smooth** by time
constant, use the latest observation time among the readings of the aligned
vector.

Set `performance_config.hold_intervals`, `minimum_hold_seconds` and
`future_tolerance_seconds` in the monitor API configuration; standalone workers
expose them as `RADAR_HOLD_INTERVALS`, `RADAR_MINIMUM_HOLD_SECONDS` and
`RADAR_FUTURE_TOLERANCE_SECONDS`. Keep source and worker clocks synchronized.
These settings form part of the checkpoint compatibility signature; a changed
alignment contract requires a new monitor baseline.

## Related pages

- [Backend API](../reference/backend-api.md)
- [Architecture](../development/architecture.md)
- [Environment variables](../reference/environment-variables.md)
- [Testing and debugging](../development/testing-debugging.md)
- [RADAR recovery](../operations/radar-recovery.md)
- [RADAR deployment capacity](../operations/radar-capacity.md)
