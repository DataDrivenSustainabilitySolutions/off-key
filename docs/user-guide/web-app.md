# User guide — web app

This page explains end-user workflows in the React frontend.

## When to use this page

Use this page for account, device, pinned items, monitor, and anomaly workflows in the UI.

## Audience

- Platform users and operators interacting with the web app.

## Main routes

| Route | Purpose | Access |
| --- | --- | --- |
| `/register` | Accept an invitation and set a password | Public |
| `/verify` | Retired; redirects to `/login` | Public |
| `/login` | Sign in | Public |
| `/forgot-password` | Request a password reset | Public |
| `/reset-password` | Set a new password with a reset token | Public |
| `/` | Monitors and selected-source evidence | Authenticated |
| `/details/:chargerId` | Telemetry details for one charger | Authenticated |
| `/services` | Legacy link to Monitoring | Authenticated |
| `/sources` | Sources: configure brokers, HTTP APIs and recorded readings | Authenticated |
| `/anomalies` | Reporting: review recent anomaly events | Authenticated |
| `/dojo` | Dojo: datasets, labels, offline runs and comparisons; `?dataset=<id>&tab=values\|runs\|compare` opens one dataset, `?suite=<id>` one benchmark suite and `&study=<id>` one of its studies, `?experiment=<id>` one experiment, `?investigation=<id>` one investigation | Members who may use the Dojo |
| `?settings=<section>` | Settings overlay above any workspace page: `account`, `preferences`, `catalogue` or `status` | Authenticated |
| `/account` | Legacy link: opens the Account settings section above Monitoring | Authenticated |
| `/system/status` | Legacy link: opens the System status settings section above Monitoring | Authenticated |

## Workspace navigation

All navigation lives in one sidebar on the left; there is no top navigation bar.
From top to bottom it holds:

- **Aberration** (the logo), which returns to dashboard home, and the
  **Hide sidebar** control.
- **Workspace**: **Monitoring**, **Sources**, **Reporting** and, for roles with
  the Dojo permission, **Dojo**. The current workspace is highlighted. Device
  details opened from a report keep **Reporting** highlighted. Pipelines and
  datasets stay where they were: in Monitoring and in Dojo.
- **Pinned**: your pinned readings and devices, when you have any.
- **Collections**: the catalogue's shared collections, when it has any.
- **Catalogue**: search and a tree of brokers, devices, MQTT topic levels and
  readings.
- **Settings** and your account at the bottom. They stay in view however long the
  catalogue is.

Pinned and Collections fold away from their headings, and the sidebar
remembers which are folded.

![The sidebar beside Monitoring: Workspace links with Monitoring highlighted, Pinned with the chosen Air temperature reading highlighted, Collections with Lab benches applied, the Catalogue narrowed to that collection, and Settings and the account at the bottom.](../assets/web-app/sidebar-desktop-light.png)

### Choosing a source

Selecting a catalogue row, or a pinned item, chooses that broker, device, topic or
reading as the source for the current workspace. Monitoring shows its monitors
and previews a reading. Sources shows its metadata and recording configuration;
a selected device lists its readings so you can configure one. Reporting shows
events involving it. The chosen row is highlighted in the sidebar.
**Show all sources** on the page clears the choice.

Choosing a branch also opens it. Opening or closing a branch with its chevron
changes only what the tree shows, never the chosen source. The source is part of
the URL, so links, reloads and the browser's Back and Forward buttons keep it.
Workspace links carry it from one workspace to the next.

### Browsing the catalogue

Brokers contain their devices, and devices may contain other devices. Below them
come MQTT topic levels. A level without branches is shown as one row, such as
`weather/roof`. Readings show their display name and unit; hover a row for its
full name and MQTT address. Readings a broker receives without a device sit
directly under the broker. An HTTP API is listed like a broker, with the levels
of its request paths below it, such as `/v1/stations`. Readings that have not received anything recently
stay in the tree.

Search matches names, identifiers, units and full MQTT paths. Results are a flat
list, each with its topic and the device or broker it belongs to. Typing never
changes the chosen source. Clear the search (Escape in the field) to return to the
tree as you left it, with the same open branches and scroll position.
Ctrl+K (Cmd+K on a Mac) opens the sidebar if needed and focuses search.

In the tree, Up and Down move between rows, Home and End jump to the first and
last row, Right opens a branch or moves into it, Left closes it or moves to its
parent, and Enter chooses the row. **Collapse all** closes every branch.

Choosing a collection narrows the tree to that collection's members. The tree
then shows **In** followed by the collection's name, and **Show every source**
(×) returns to the whole catalogue. Choosing a collection does not change the
chosen source.

### Showing and hiding the sidebar

**Hide sidebar** gives the page the full width; **Show sidebar** at the top left
brings the sidebar back. Toggling it keeps the page at the same vertical position.
Drag the sidebar's right edge to resize it, or focus the
edge and use the arrow keys. Double-click the edge to restore the default width.
The width, whether the sidebar is shown, open branches, folded categories, the
chosen collection and the **Recently active** filter are remembered for your
account in this browser. If browser storage is unavailable, they last for the
session.

On phones, **Show sidebar** opens the same sidebar as a drawer. Choosing a
workspace or source closes it. **Close navigation**, Escape or a tap outside also
closes it, and focus returns to **Show sidebar**.

![The dark theme with a broker and a long topic branch open in the catalogue tree.](../assets/web-app/sidebar-desktop-dark.png){ width="640" }
![The phone drawer with the catalogue scrolled into view and Settings and the account still at the bottom.](../assets/web-app/sidebar-mobile-light.png){ width="240" }

## Authentication workflow

1. Ask your organization administrator for an invitation.
2. Open the invitation link and choose a password of at least 12 characters.
3. Sign in and receive a bearer token.
4. The frontend API client attaches that token to subsequent requests.

Opening a protected link while signed out takes you to **Sign in**. After login,
you return to that page with its selected item, filters and URL fragment intact.
The destination also survives reloading the login page or signing in again after
your session expires. Opening the login page directly takes you to Monitoring.
Application invitations and member roles control access; the GitHub allowlist for
infrastructure administration is separate.

Every sign-in keeps its short access token in memory and renews it silently from an HttpOnly session cookie through `/v1/auth/refresh`, so open tabs stay signed in and new tabs sign in on their own. A sign-in lasts 12 hours and ends when the browser closes; with **Remember this device** it lasts 30 days across restarts. Five minutes before it ends, a notice offers to sign in again. If the server cannot be reached for a moment, the page stays as it is and renewal keeps retrying. When a sign-in does end, unsaved setup work is kept and comes back when you sign in again as the same member; signing out, or another member signing in, discards it.

In local development, invitation and password-reset messages are available in Mailpit at <http://localhost:8025>.

**Account → Signed in** shows your email, your role and what it lets you change.
Members whose role can manage members handle invitations, roles and access under
**Account → Members** and **Account → Roles**. Disable a member to revoke
their access. Once disabled, **Remove** permanently deletes their account and personal
pinned items after confirmation. Shared catalogue data, monitors and reports
are kept. A removed member needs a new invitation to return.
**Account → Agents** gives a program a key to work with in place of a person.
The key is shown once, when it is created. Every key can read, design, test on
history and propose. The choice beside a key says what it may start itself:
**Proposes only**, **Starts in shadow**, where its monitors record the alarms
they would raise and raise none, or **Starts live**. **Revoke** stops a key at
once. What a key
proposes waits under **Proposals** on the Monitoring page for a member who
manages monitors (see
[Visual monitoring pipelines](monitoring.md#visual-monitoring-pipelines)).
An agent that speaks the Model Context Protocol (MCP) needs two things: the
address `https://<dashboard>/api/v1/mcp`, which stands beside a new key, and
the key, sent as the header `Authorization: Bearer <key>`. It then finds what
it may do as tools, from reading the devices to proposing a design (see
[MCP server for agents](../reference/backend-api.md#mcp-server-for-agents)).
Most clients take both in their configuration:

```json
{
  "mcpServers": {
    "aberration": {
      "type": "http",
      "url": "https://<dashboard>/api/v1/mcp",
      "headers": { "Authorization": "Bearer offkey_…" }
    }
  }
}
```

Every member can view the shared workspace and edit their own pinned items. A role
adds permissions to manage sources, monitors, alarms or members; Administrator
holds all of them. Controls a role does not cover stay hidden.

## Settings and system status

Open **Settings** from the account menu at the bottom of the sidebar
to choose **Light**, **Dark**, or **Follow system** under **Appearance**. Changes apply immediately and are saved in this browser on
this device. Follow system also responds to changes in the device's appearance.
Settings opens over the current page, preserving your workspace and unsaved input.
Close it with the close button or Escape to return to the page.

Account, Appearance, Catalogue and System status share one settings overlay. It
opens above the page you are on, which keeps running underneath, and closing it
(the close button, Escape, a click outside or the browser's Back button) returns
you to that page as you left it. The open section is part of the address, for
example `/sources?settings=status`, so it can be linked to and survives a reload.
Switching sections does not add browser history.

Open **System status** in Settings for live collection diagnostics, database size and
retention information. Collection status refreshes automatically every three
seconds; **Refresh storage** requests updated database measurements. The former
`/system/status` and `/account/settings` links open this section above Monitoring.

Select your email at the bottom of the sidebar to open the account menu with
**Settings** and **Sign out**. In Settings, **Account** shows who is signed in
and, for members who manage members, member access and roles. **Catalogue**
imports and exports the catalogue. Brokers, devices, readings and collections
are added from **Add** on the Sources page; an empty catalogue also offers
**Add broker** in the sidebar.

## Readings and telemetry workflow

1. Browse the MQTT catalogue or search for a reading.
2. Select the reading in **Monitoring** to see its latest value, age and history.
   Hover over the age for the exact timestamp or open **Source details** for the catalogue path.
3. Switch to **Sources** to inspect or change the selected reading's recording policy.
4. Open its monitor to review detector evidence and configuration.

Device details at `/details/:deviceId` show a device's recorded readings with
category and time-range controls. Readings of a broker that have no device open
at `/details/broker/:brokerId`.

Numeric history automatically shows bucket averages when readings are too dense
to distinguish, with a faint band for each bucket's minimum and maximum. Zooming
in restores individual samples when they fit. Hover a point for its interval,
range and sample count. Boolean states remain unchanged.

Every pane of a chart shares the same intervals, and each kind of series is
summarised by what it means:

| Series | In each interval | Why |
| --- | --- | --- |
| Reading, detector input | Mean, with a band from its lowest to its highest value | The level and how far values strayed from it |
| Forecast | Mean of the expected value and of each bound | It is compared with the mean of its input |
| Anomaly score, sequential evidence | The highest recorded result; an alarm wins over a higher quiet result | A mean would average an alarm away |
| Boolean state | Every change | A state has no average |

A score's interval result is a real recorded observation, so its threshold and
alarm state stay exact; the tooltip says how many results it is the highest of.
A reading with long pauses still draws every burst, and a value with no
neighbour is drawn as a dot. The thresholds and alarm zones are those of every
result, so they are identical in both modes.

The waveform button beside the zoom controls switches automatic averaging on or
off without changing the selected time range. It applies to every pane of the
chart. Its highlight indicates automatic
mode; hover or focus it for the current averaging interval. The table button
beside it, **Show values**, lists the values behind the chart, newest first. In
Raw mode those are the exact readings, to the millisecond. Raw
always covers the whole selected range. Where it holds more readings than the
chart has pixels, each pixel column keeps its first, last, lowest and highest
reading, so the line looks the same and every spike stays; zoom in far enough
and every reading is shown.

## Data-source activity

Every reading in the catalogue, under **Pinned** and in the tree, shows one
circle. Brokers, devices, topics and collections show their name only. The fill
says whether values are arriving; the colour says whether the reading needs you.

| Circle | State | Meaning |
| ------ | ----- | ------- |
| Filled, teal | Receiving | A value arrived within three of its usual intervals (at least 2, at most 30 minutes). |
| Outline, teal | Waiting | Recording or a live view is on and the broker is connected, but no fresh value arrived. |
| Outline, grey | Off | The reading is in the catalogue, but nothing records it and no live view is open. |
| Red | Anomaly | A monitor raised an anomaly on it in the last 24 hours; filled while values still arrive. |
| Outline, amber | Problem | A running monitor watches it but no fresh value arrives. |

A broker shows an amber circle only while its recording connection is
reconnecting or cannot be reached. Beside a name, a faint number counts the
anomalies of the last 24 hours, up to **99+**. Devices, topics, brokers and
collections show the sum over their readings, each monitor counted once, so an
anomaly never hides in a closed branch. Hover or focus a row to read its state.
Retained snapshots and stored history do not count as fresh values. Browsing
alone starts no collection.

The **Recently active** filter icon beside the **Catalogue** heading keeps
filled-circle readings and the paths leading to them. It also filters search and
the members of a chosen collection, updates as traffic starts or becomes stale, and
remembers your choice in this browser. Pinned items stay listed. Turn it off to show
the full catalogue again. Filtering keeps the current source selected and does not
start a connection or change recording. An empty filtered tree shows **No recently
active topics.** with an underlined **Show all topics** action beneath it. This
turns off the filter and keeps your open branches, search and source selection.

Configure recording under **Sources**. Broker and topic policies can cover several
readings; review the affected scope before applying changes. Including readings
added later requires an explicit opt-in. Roles that manage sources can also use **View live**
to preview configured sources whose recording is off, and **Stop live view** to end
that preview. Previewing does not enable background recording.

**Add broker** offers two types. An **MQTT broker** sends messages on topics. An
**HTTP API** is asked for a request path at an interval: give it a host, a port
and a scheme, then add readings with a request path such as
`/v1/stations/7/latest` and the payload field to read from the reply. Recording
an HTTP API starts at one request a minute; choose another interval under
**At intervals**. If the reply states when its value was measured, enter that
field as the reading's **Source timestamp**, and a repeated measurement is
recorded once. Your operator decides which APIs may be reached.

## Pinned items

1. Pin a monitor in Monitoring or a reading in its preview.
2. Select **Pinned** in the filters on Monitoring to show pinned monitors.
3. Pinned readings and devices appear under **Pinned** in the sidebar;
   select one to choose it as the source.

Pinned items belong to your account and follow you to every browser. Agents and
scripts read and change the same list through `/v1/favorites`.

## Monitors workflow

The [visual monitoring guide](monitoring.md#visual-monitoring-pipelines) explains
templates, the typed graph, reading selection and live inspection.

Open **Monitoring** at `/` to inspect monitors. Each row names the monitor and
the device and broker it listens to, the readings it watches, its phase and its
alarms of the last 24 hours with when the last one came. The phase is
**Watching** once the monitor raises alarms, **Shadow** when it only records
them, and **Starting**, **Waiting for data**, **Learning**, **Calibrating** or
**Training** with a progress bar while it prepares; a hollow dot marks those.
An amber or red phase needs attention, and the line under it says what is
wrong, such as which reading sends no value. Removing a monitor also releases
its claimed readings.

## Reporting workflow

1. Open **Reporting** at `/anomalies`.
2. Review events grouped by day. Each event names its device, or its broker for
   readings without a device, and the readings it is about.
3. Narrow the events by reading, time range and p-value. With several devices in
   scope, each reading is listed with its device's name.
4. Open a source or signal to inspect its readings around the event, or open the
   detection description for the full anomaly. Multivariate events show their
   involved readings without attributing a cause to a single reading.
5. Use **Copy link** to share an anomaly with another signed-in member. The event
   ID remains available under **Technical details** for API requests and logs.
6. Select individual rows, select all matching events across pages, or choose
   **Delete all** to clear the current scope and filters. Review the exact count
   before confirming. New arrivals are excluded, and deletion cannot be undone.

The compact **Latest** status shows recency; hover over it for the exact time.
Detector results describe statistical evidence, not operational severity.

## Dojo workflow

The Dojo tries detection designs on stored data before anything is monitored
live. Nothing in it claims readings, starts monitors or writes to Reporting.

1. Open **Dojo** at `/dojo`. Its front page has three views: **Datasets** lists
   your own data, **Benchmarks** lists suites and the public series
   imported for them, and **Experiments** lists experiments run over suites, and **Investigations** the questions answered with them. Every list orders by the header you press, and the
   checkboxes pick rows for **Delete selected**, which deletes the chosen
   suites before the chosen datasets in one request. The chosen rows leave the
   list at once; any the server refuses come back, named with the reason. **Upload CSV** copies a file into a new dataset;
   **Copy recorded readings** copies the numeric readings of the device or
   reading selected in the catalogue: everything still stored, the last 30
   days, 7 days or 24 hours, or a window you type. **Copy to Dojo** on a
   device's Reporting page, and on a reading or device preview in Monitoring,
   does the same for that device or reading without a catalogue selection and
   opens the new dataset. Under **Benchmarks**, **Add public series** searches a public anomaly
   benchmark, today the UCR Time Series Anomaly Archive of Wu and Keogh
   (250 series, each with one labelled anomaly after an anomaly-free training
   part), and imports up to 20 series. Each becomes a dataset with its anomaly
   as a label; its description names the training part and the citation. A
   series imported before is not imported again. A CSV upload can mark known
   anomalies too: name a **Label column** of 0 and 1, and each run of rows
   marked 1 becomes a label. A dataset is frozen: retention and catalogue
   edits never change it.
2. Open a dataset. **Labels** shows its series; choose **Mark in the chart**
   and drag across a known problem, or type the window, then **Add label**. The
   range is outlined in the chart until you add it. Labels may touch but not overlap. For a dataset copied from
   recorded readings, **Recorded alarms** lists the alarms live monitors
   raised on those readings during its time span, grouped when they came less
   than ten minutes apart; **Add as label** keeps one as it is, **Adjust**
   puts it into the form first, and **Add all as labels** takes every one no
   label covers yet.
3. **Runs** starts a run: choose a template or a design from the library, check
   which series feeds each input, and start it. The run replays the dataset in
   time order through the same alignment, learning and scoring as a live
   monitor; its progress updates while it runs. Tick **Compare calibration
   methods** to have the run also try the fixed split and every calibration
   method that adapts on its own detector scores. The run takes longer. A
   design that alarms on a conformal martingale has no boundary on its scores,
   so the option is off for it.
4. Under the runs, **Comparison** puts up to six finished runs side by side:
   tick them in the runs table (the three newest are ticked when it opens).
   It shows their alarms under the values, one row per run, where alarms one
   after the other are one red bar and labels are grey bands. Five key
   metrics come first: labels detected, median delay, false alarms per day,
   VUS-PR and separate alarms per day. **All metrics** shows every row; point
   at a metric's name for what it measures. The best value of a metric is
   bold. **PR-AUC**, **VUS-PR** and **AUROC** judge the scores before any
   threshold: how well they rank labelled values above the rest. VUS-PR also
   credits a score that peaks just before or after a label. With exactly one
   label, **Top score at the label** says whether the highest score came
   within 100 values of it, as the UCR anomaly archive scores a series.
   **In alarm on clean data**, **inside labels** and **after labels** split
   the share of scored values in alarm by where they lie. After a label means
   as long again as the label lasted, or until the next one: a design that
   learned a fault as normal alarms when the fault ends, so a high share there
   is the sign. **Not learned** shows, for a design that does not learn from
   alarms, the share of scored values its detectors did not learn and how
   many stretches of them came in a row.
   **Score persistence** is the correlation of the scores 20 values apart:
   above 0.7 the scores follow the level of the series, so the detector says
   where the series is rather than what is unusual, and a Lags or Change step,
   or a forecaster, before it should help. The last rows need no labels:
   **Separate alarms per day**, **Score trend over the run** (the rank
   correlation of the scores with time) and **Scores follow an input** (the
   strongest rank correlation of the scores with an input's value), then
   **Alarms back within 10 values**, the share of alarms that begin within
   10 values of the previous one's end, and **Alarms no other run raised**,
   the alarms no other compared run raised within 10 usual intervals: where
   the designs disagree is where a label helps most. Under
   **Without labels**, a run's findings say in words what stands out: a long
   warm-up, a threshold among ordinary values, alarms that begin right after
   gaps in the data more often than chance, alarms that flap, scores that
   grow more unusual over the run or follow an input's level, and scores that
   are mostly one value. None of them assumes the scores keep one distribution, so they hold
   on series whose level moves. The warm-up, which has no scores, is left out
   of the label metrics. Editing a label re-scores every
   run at once. Below, **Calibration
   methods** ranks what a run that compared them found: for each method, how
   many labels it would have detected and how soon, its false alarms per day
   and the share of results it would have alarmed on. Every method saw the
   same scores at the same alarm rate; the row marked **This run** is the
   design's own calibration step with its settings, the others run with their
   defaults. A method that stopped on an error is listed last with the reason
   and shows only what it found until then. To use a better method, change the
   design's calibration step.
5. **Use as template**, on a finished run, saves its design to the template
   library; it needs the permission to manage monitors. **Start a monitor**
   then opens the template in Monitoring with each input set to the recorded
   reading its series was copied from, where that reading is still collected
   and fits. Inputs fed by an uploaded series are chosen there.
6. **New suite**, under **Benchmarks**, gathers labelled datasets into a benchmark suite, up to 50 in
   the order you tick them. A suite's datasets never change, so its studies stay
   comparable, and a dataset in a suite cannot be deleted until the suite is.
   A suite an agent made says **Not yet reviewed** until a member opens it and
   chooses **Mark reviewed**. On the suite's page, **New study** runs one design
   over every dataset: each input reads the series of the name you choose, or,
   left **Automatic**, a dataset's only series or the series named like the
   input. A study is refused, with nothing queued, when a dataset lacks a series.
   It takes one place in the run queue, and single runs go before it.
   **Studies** lists every study in one list: ranked ones first, by VUS-PR,
   then PR-AUC, then detection rate, averaged over the datasets; studies whose
   runs have not all finished and been scored follow with their progress.
   Tick two ranked studies and choose **Compare** to pair them dataset by
   dataset on one metric, count where the challenger is better or worse, and
   get a Wilcoxon signed-rank p-value: a small one means the difference is
   unlikely to be chance across these datasets, not that it holds elsewhere.
   **Delete** removes the ticked studies. While one of them still runs, the
   bar offers **Cancel** instead, and **Delete** returns once it has stopped. A
   study's name opens its page, with its run and metrics for each dataset.
   **Datasets** lists the suite's datasets.
7. **Fault suite**, on a dataset, tests designs on data that has no labels,
   such as a setup's recorded history. The **screening protocol** (the
   default, 48 copies) and the **full protocol** (about 90) plant one fault
   per copy from a fixed grid: sudden steps, slow drifts that recover or not,
   gain errors, rising noise, spikes, frozen values, gaps and impossible
   values. Sizes are multiples of the reading's short-term noise (σ), lengths
   count observations against the design's calibration window, and every
   fault starts after the warm-up you give, clear of the dataset's labels and
   gaps. A clean copy without faults comes with them. A **practice** suite
   takes your seed; a **test** suite draws its own and keeps where its faults
   lie from agent keys. **Free draw** instead writes faults of the kinds you
   choose at drawn places after a clean start. The same seed writes the same
   faults again.

   A study on a protocol suite shows **Planted faults**. It first checks the
   design against a false-alarm budget on the clean copy (1 alarm a day and
   1% of the time in alarm). Then, per fault type, it shows how many faults
   were caught, the size at which half and nine in ten are caught, catches
   beyond what the alarm rate would hit by chance, how many simple rules
   already catch, and how many the design catches that the rules miss. A fault
   counts as caught only where the clean copy stayed quiet, so an alarm that
   never stops earns nothing. Missing a fault type is a fair result.

   The simple rules are held to the same budget: they run over the clean copy
   too, and the panel says how often they would alarm there. Rules that catch
   many faults by alarming several times a day are no bar for a design that
   stays within the budget.

8. **Experiments** run several designs over several suites at once, with
   settings varied and repeated over seeds. Agents start them with
   `run_experiment`, and anyone else through the API. An experiment's page
   shows one table: arms as rows, suites as columns, and in each cell the
   mean ± standard deviation over the repeats of the metric you choose. Any
   number a run reports can be chosen, such as VUS-PR, false alarms per day or
   the share in alarm after a label. **Against the baseline** pairs every
   arm with the arm you choose on the same dataset and repeat, and says
   whether the difference could be chance. **Export CSV** saves every run with
   its metrics, dataset, design fingerprint and the code version that ran it.
   **Trade-offs** weighs several numbers at once: choose two or more
   objectives, each with higher or lower is better, and add constraints such
   as replay time at most 60 seconds. The chart plots two objectives; arms on
   the front, which no other arm beats on every objective, are named, arms
   behind it are grey, and arms that break a constraint are hollow. The table
   below says for each arm which arms beat it or which constraint it breaks.
   **Cancel runs** stops what still runs; deleting an experiment removes its
   studies and runs but keeps the suites.

9. **Investigations** keep how a question was answered. **Ask a question**
   opens one for agents to work on; agents also open their own with the
   `investigate` tool. An investigation's page leads with its status, the
   latest conclusion and a bar of how its cases lean, then shows the record
   in the order it was written: the protocol, evidence drawn as the cited
   experiment's front or table, and cases drawn as the run's values around a
   dashed window, with labels and alarms. A protocol written after the first
   evidence is marked, because it may describe results rather than plan
   them. Once there is a conclusion, **Review the conclusion** accepts,
   questions or rejects it with a reason; the list shows those waiting as
   **Waiting for review**. Entries cannot be changed or removed.

A design that is still being built is tested without leaving it: **Test** in
the monitoring setup copies the recorded values of its readings into a dataset
and runs the design on them. The dataset and the runs appear here like any
other. See [Visual monitoring pipelines](monitoring.md#visual-monitoring-pipelines).

## Expected errors and operator actions

| UI message pattern | Typical cause | Action |
| --- | --- | --- |
| Login failed or unauthorized | Invalid credentials, expired session, or unverified account | Verify the account and sign in again |
| No brokers configured yet | The catalogue has no brokers | Add a broker in Sources or import a catalogue |
| Telemetry request failed | API or database latency/outage | Check API Gateway, TACTIC, and database health |
| Monitoring start failed | Invalid configuration, a reading that is not recorded as a number, readings of different devices, or orchestration failure | Record the readings under **Sources**, retry with defaults and inspect TACTIC logs |

## Related pages

- [Monitoring](monitoring.md)
- [Backend API](../reference/backend-api.md)
- [Testing and debugging](../development/testing-debugging.md)
