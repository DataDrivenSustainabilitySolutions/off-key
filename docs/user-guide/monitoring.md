# Monitors

A monitor is a detection design running on live readings. It learns what is normal, scores every new observation and raises an alarm when the score is surprising enough.

![The monitor list: four monitors with their readings, phase and anomalies of the last 24 hours.](../assets/product/monitoring-light.webp#only-light)
![The monitor list: four monitors with their readings, phase and anomalies of the last 24 hours.](../assets/product/monitoring-dark.webp#only-dark)

## Create a monitor

1. Open **Monitoring** and choose **Create**.
2. At the **Input** step, pick the device under **Readings from** and its readings under **Readings to monitor**.
3. Keep the starting design, or **Load template**. See [Composer](composer.md).
4. **Start monitoring**.

| Rule | Detail |
| --- | --- |
| Readings are recorded numbers | Switch recording on in [Sources](sources.md) first. |
| One device per monitor | Up to 100 of its readings. |
| One monitor per reading | A reading belongs to one active monitor. Stop or remove that monitor to use the reading elsewhere. |

## Phases

Each row of the monitor list names the monitor, its device and readings, its phase, and the alarms of the last 24 hours.

| Phase | Meaning |
| --- | --- |
| **Starting** | The design is checked and the monitor is being started. |
| **Waiting for data** | Running, but a reading has not sent a value yet. |
| **Learning**, **Training** | Detectors learn what is normal. No alarms yet. |
| **Calibrating** | Scores are collected to set the alarm boundary. No alarms yet. |
| **Watching** | Scoring every observation and raising alarms. |
| **Shadow** | Scoring every observation; alarms are recorded but not raised. |

An amber or red phase needs attention. The line under it says what is wrong, such as which reading sends no value. **Monitor settings** in the composer show how long the phases before the first alarm take.

## How a monitor learns

A design has no strategy to choose. Its detectors decide how it learns, and one design can mix them.

| Detector | Learns | Suits |
| --- | --- | --- |
| **Fitted once** | Trains on a window, calibrates, then stays as it is. | Stable systems with a known normal period. Slow faults do not become normal. |
| **Learns continuously** | Scores each observation, then learns from it. | Systems whose normal drifts. |
| **Pretrained** | A forecaster with downloaded weights. | Readings with a pattern over time. |
| **No training** | A rule: the value of one feature is the score. | Hard limits and known relations. |

## Alarms

The alarm budget, **Alarms while nothing is wrong** in **Monitor settings**, sets how many scores may lie above the boundary per hour, day or week while the system is healthy.

| Calibration | Detection rule | Behaviour |
| --- | --- | --- |
| **Fixed split** | Conformal alarm policy, or calibrated score threshold | Ranks every score against a calibration window that then stays fixed. Keeps alarming while a problem lasts. |
| Adaptive methods | Exceedance rule | Keeps moving the boundary as scores arrive. Follows drift, and learns a lasting problem as normal. |

**Exceedances in a row** above 1 ignores short spikes. Details are under [Steps](steps.md#calibration-and-detection-rules).

Alarms appear in [Reporting](evidence.md), on every chart of the readings involved, and by email to the configured recipients.

## Shadow runs

Tick **Shadow run** in **Monitor settings** to start a monitor that learns and scores like any other and raises no alarm. Each alarm it would have raised is kept as muted evidence, an open dot on its chart.

Use it to see how often a new design would alarm before anyone is alerted. **Take live** on the monitor's **Overview** opens its update with **Shadow run** cleared. The live monitor learns anew before its first alarm.

## Health and coverage

| Signal | Meaning |
| --- | --- |
| Degraded | A required reading is stale, scoring stopped, or evidence waits too long to be stored. The overview names the reading. |
| Coverage | Observations the monitor could not score: stale, invalid or skipped values. New traffic does not repair a gap; the warning stays on record. |
| **Run timeline** | What the run went through, newest first: setup, each phase, thresholds, coverage losses, crashes and how it ended. |

## Observation time and alignment

Readings arrive at their own rates. An observation is the latest value of every reading at one moment.

- The payload's `timestamp` is the observation time. Receipt time is used only when it is absent.
- The most frequent reading paces observations.
- A reading's last value stays usable for three of its usual intervals, and at least 30 seconds. An observation that would use an older value is dropped and counted as a coverage gap.
- Values with a time more than 5 seconds in the future, or not later than the previous value of the same reading, are rejected.

## Change a monitor

**Edit monitor** opens the running design. **Update monitoring** replaces the monitor: the new one learns and calibrates again before its first alarm, and the old one keeps running until the new design has passed its check.

While you edit, cards are marked **New** or **Changed** against the running design, and step settings say what changed, such as *Factor 5, was 3*.

## Stop and remove

1. Select the monitor and choose **Stop and remove monitor**.
2. Tick **Also erase its results and anomalies now** to erase them at once.

A removed monitor keeps its results. The **Ended** filter of the monitor list shows it, and **Erase its data** in its menu removes them later. Its alarms stay in Reporting until they are erased or pass the retention period. Removing a monitor releases its readings.

## When something is wrong

| Symptom | Likely cause | Action |
| --- | --- | --- |
| Start is refused | A setting is invalid, or a reading already belongs to a monitor | Open the issue named in the list; check the active monitors. |
| No evidence yet | No values arrive, or the monitor still learns | Check the reading's activity and the phase. |
| Evidence but no alarms | Scores have not crossed the boundary | Inspect the evidence before changing the design. |
| Failed or restarting | A step failed, or the worker ran out of memory | Open **Run timeline**. |
| Forecaster scores nothing | Its model weights are not downloaded | **Download** in the step's settings. |
