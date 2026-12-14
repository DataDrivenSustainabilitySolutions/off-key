# Alarms and evidence

Every scored observation is stored as evidence, and every alarm can be traced to the numbers that caused it. Reporting lists the alarms; the charts show the evidence.

![A reading's chart with its score pane: one score crosses the threshold without an alarm, and a red band marks where the monitor alarmed.](../assets/product/evidence-light.webp#only-light)
![A reading's chart with its score pane: one score crosses the threshold without an alarm, and a red band marks where the monitor alarmed.](../assets/product/evidence-dark.webp#only-dark)

## Reporting

1. Open **Reporting**. Alarms are grouped by day; each names its device and the readings it is about.
2. Narrow by reading, time range and p-value, or choose a source in the catalogue.
3. Open an alarm for its description, or a reading for its values around the alarm.

| Action | Effect |
| --- | --- |
| **Copy link** | A link to one alarm for another signed-in member. |
| **Technical details** | The event ID, for API requests and logs. |
| **Copy to Dojo** | Copies the device's recorded readings into a [Dojo](dojo.md) dataset. |
| Delete, **Delete all** | Removes the selected alarms, or every alarm in the current scope. Needs the permission to manage alarms and cannot be undone. |

An alarm on several readings shows all of them without attributing a cause to one. Alarms are also emailed to the configured recipients, one message a minute, with a link to each. A detector's result describes statistical evidence, not operational severity.

## Charts

A reading's chart stacks panes that share one time axis, zoom and crosshair. Values appear under the pointer.

| Pane | Shows |
| --- | --- |
| Reading | The recorded values. |
| **Detector inputs** | Features the detector scored, where they differ from the reading. |
| **Scores** | The score or sequential evidence against its threshold, a dashed line. |
| **Forecast** | For forecasters: the forecast as a dashed line and its calibrated interval as a band. |
| **Residuals** | Observed minus forecast, with the interval around zero. |
| Anomaly strip | Under the time axis: when the monitor alarmed across the whole visible history. |

| Mark | Meaning |
| --- | --- |
| Red line or band | An alarm, and nothing else. |
| Darker grey score | Above the threshold without an alarm, because the rule waits for more results. |
| Open dot | A muted alarm: a shadow run, or a **Mute alarms** step. |
| Coloured stretch outside the interval | The value left the forecast interval. Not an anomaly by itself: a 90 % interval leaves one in ten outside by design. |

On a reading watched by several monitors, the chart switches between **Raw data** and each monitor. Raw data puts every monitor's alarms on one strip, each in its monitor's colour.

## Averaging

Dense history is drawn as interval averages. Zoom in and individual values return. The waveform button switches averaging off; **Show values** lists the values behind the chart.

| Series | In each interval |
| --- | --- |
| Reading, detector input | The mean, with a band from its lowest to its highest value. |
| Forecast | The mean of the expected value and of each bound. |
| Score, sequential evidence | The highest recorded result. An alarm wins over a higher quiet result, so averaging never hides one. |
| Boolean state | Every change. |

## Retention

Telemetry, evidence and alarms are kept for the retention period shown under **Settings → System status**. A removed monitor keeps its results until they are erased or pass that period.
