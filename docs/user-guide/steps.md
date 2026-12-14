# Steps

Every step a design can hold, by family. **About** in a step's settings explains each one in the app.

## Families

| Family | Role | Learns |
| --- | --- | --- |
| **Input** | Joins the chosen readings into one observation. | No |
| **Prepare** | Cleans and derives features, one observation at a time. | No |
| **Combine** | Computes one feature from several. | No |
| **Normalize**, **Reduce** | Scale or project features. | Yes |
| **Route** | Select, rename, merge, gate and mute. | No |
| **Detector** | Turns features into one score. | Mostly |
| **Calibration** | Makes scores comparable: how surprising is this one? | From scores |
| **Detection rule** | Decides when a score is an alarm. | No |
| **Evidence output** | Stores scores, evidence and alarms. | No |

Steps that do not learn run before anything learns, and compute the same values live and in a [Dojo](dojo.md) replay.

## Shared settings

| Setting | Meaning |
| --- | --- |
| **Applies to** | The features the step uses. Unchecked features pass through unchanged. |
| **Result** | Replace the values, or **Add new features** and keep the originals. |
| **Suffix**, **Name** | Names the added feature, such as `dc_voltage_mean60`. A name that already arrives is refused. |
| **Window** | How many recent values the step keeps: at most 3,600 per feature and 50,000 per design. The step has its first value once the window is full. |

## Prepare

| Step | Computes | Adds |
| --- | --- | --- |
| **Smooth** | An exponential or rolling average, or one by a **Time constant** in seconds. | Replaces |
| **Despike** | The window's median in place of a value further than **Threshold** robust deviations from it. | Replaces |
| **Change** | The difference or percent change since **Lag** observations back, or the value from then. | `_diff1` |
| **Lags** | Values from several observations back, so a detector that judges one row at a time sees a pattern over time. | Lagged copies |
| **CUSUM** | How far values have drifted from their usual level, summed over observations. | Drift sum |
| **Deseason** | The value less its usual level at this time of day or week. Optionally takes out the trend. | Replaces |
| **Rolling statistic** | Mean, median, min, max, standard deviation, range, sum, quantile, IQR, MAD, slope, z-score, robust z-score, rank, RMS, skewness or kurtosis of the window. | `_mean60`, `_q10_60` |
| **Rolling relation** | Correlation, covariance, slope or residual against another feature over the window. | `_corr60`, `_beta60` |
| **Accumulate** | A running total, minimum, maximum or count. **Reset when** starts it over. | `_total`, `_count` |
| **Hold** | The value from the last observation where **Update when** held. | `_held` |
| **Math** | Logarithm, square root, absolute value, square, or scale × x + offset. | Replaces |
| **Range check** | Clips values to **Low** and **High**, or skips observations outside them. | Replaces |
| **Time features** | Seconds since the previous observation (`dt`), hour, weekday, and daily and weekly cycles, in a **Time zone**. | `dt`, `hour`, `weekday` |

An observation a step cannot use is skipped as a whole: a logarithm or root outside its domain, a division by zero, or a value outside a skipping range check. Nothing learns from it, and it counts as a coverage gap. Evidence always keeps the raw readings.

## Combine

| Step | Computes |
| --- | --- |
| **Aggregate** | Mean, sum, minimum, maximum, standard deviation or range across two or more features. |
| **Formula** | One feature from an expression, such as `dc_voltage * dc_current`. |
| **For each feature** | One formula run once per chosen feature, with `x` standing for it: `x / i_mean - 1`. |
| **Calculate** | Several named features, one `name = formula` per line. A line can use the names above it. |
| **Set feature** | A named feature, replaced in place if it exists. |
| **Condition** | A flag: 1 while its condition holds, 0 otherwise. |
| **Constant** | A named value on every observation, such as `limit = 80`. |

### Formulas

| | Available |
| --- | --- |
| Operators | `+ - * / ^` and parentheses |
| Comparisons | `<  <=  >  >=  ==  !=`, joined with `and`, `or`, `not` |
| Choice | `if(condition, when_true, when_false)`. Only the chosen branch is evaluated. |
| Functions | `abs` `sqrt` `log` `log1p` `exp` `min` `max` `clip(value, low, high)` |
| Rounding | `round` `floor` `ceil` `sign` `mod(x, divisor)` |
| Several values | `mean(a, b, …)` `sum(a, b, …)` `hypot(a, b, …)` |
| Angles | `sin` `cos` `atan2(y, x)` `pi()` |

A name with other characters goes between backticks: `` `dc-voltage` ``. Guard a division on the feature itself, `if(dc_current != 0, power / dc_current, 0)`, and the observation is not skipped. **Range** below a formula shows the values its result can take.

## Gate and Mute alarms

| | **Gate** | **Mute alarms** |
| --- | --- | --- |
| While its condition… | does not hold, observations stop here. | holds, no alarm is raised. |
| Detectors | Neither learn nor score those observations. | Learn and score as usual. |
| Evidence | Recorded as held back; not a coverage gap. | The alarm is kept as muted, an open dot on the chart. |
| Use for | A standstill the detector should not learn, such as `dc_current > 1` to monitor only while charging. | A run-up whose alarms would be noise, such as `speed < 100`. |

## Normalize, reduce and route

| Step | Does |
| --- | --- |
| **Standard**, **Min-max**, **Robust scaling** | Scale each feature. Robust scaling uses the median and quartile range, so spikes shift it less. |
| **Centered PCA**, **Random projection** | Replace features with fewer components. |
| **Expected value** | Fits a **Target** from the other features and gives the residual, such as a pump's current against flow and pressure. |
| **Select features**, **Rename features** | Choose or rename what goes on. |
| **Pass through**, **Merge features** | Keep a branch raw, and join branches in a fixed order. |

Each learned step exists fitted once and online, such as **Standard scaling** and **Online standard scaling**. It moves to its counterpart when the detector it feeds changes how it learns.

## Detectors

A detector turns the features that reach it into one score. Scores are model-specific; the calibration step makes them comparable.

| Learns | Models |
| --- | --- |
| **Fitted once** (PyOD) | Isolation forest · k-nearest neighbors · Local outlier factor · One-class SVM · Histogram-based outlier score · Principal components |
| **Learns continuously** ([aberrant](https://github.com/OliverHennhoefer/aberrant)) | Online isolation forest · Sliding-window isolation forest · Mondrian isolation forest · Random cut forest · Random histogram forest · Half-space trees · xStream · LODA · Online ECOD · Online COPOD · k-nearest neighbors · Local outlier factor · Adaptive-kernel one-class SVM · Moving z-score · Moving median deviation · Moving Mahalanobis distance · Moving correlation · Moving covariance · Matrix profile · DAMP discords |
| **Forecasters** | Autoregressive · Holt-Winters · Kalman · Seasonal naive · Lag · Echo state · Ensemble. They forecast the next value and score the miss. |
| **Pretrained** | **Timestral forecaster**. Its weights live in the deployment's forecast service. |
| **No training** | **Rule detector**: the value of the one feature it reads is the score. A formula before it states the rule, such as `if(temperature > 80, 1, 0)`. |

The model picker describes each model in one line and filters by the number of features that arrive.

| Note | |
| --- | --- |
| Several detectors | Up to four per design. Each score is ranked against its own calibration scores; **Combine detectors** takes the **Strongest** or the **Average**. |
| Half-space trees | Expects features scaled to 0 to 1; choosing it adds min-max scaling. |
| Matrix profiles | Windows count observations, not seconds. Use readings that arrive at a steady rate. |
| Pretrained weights | Listed under **Model weights** with their state. **Download** fetches them before a monitor needs them. |

## Calibration and detection rules

The calibration step turns a score into how surprising it is. Each method says what it holds.

| Holds | Methods |
| --- | --- |
| **Exact while data stays alike** | **Fixed split** ranks every score against a calibration window that then stays as it is. **Rolling split CP** ranks against the most recent scores. |
| **Long-run alarm rate** | ACI · DtACI · AgACI · Quantile tracker · Conformal PID · NexCP · SF-OGD · SAOCP · BOCPD + ACI. The boundary moves so the share of scores above it approaches the **Target alarm rate**. |
| **No guarantee** | ECI · Bayesian belief CP · Changepoint CP · BOCPD · Discounted Bayes · SPOT · DSPOT |

| Detection rule | Alarms when | Used with |
| --- | --- | --- |
| **Conformal alarm policy** | Evidence of change builds up: a martingale over the p-values crosses its threshold. | Fixed split, with detectors all fitted once. |
| **Calibrated score threshold** | A score passes a quantile of the calibration scores. | Fixed split, with a detector that learns continuously, a pretrained one or a rule. |
| **Exceedance rule** | **Exceedances in a row** scores lie above the boundary. More than one ignores short spikes. | Methods that adapt. |
| **Fixed threshold** | A score is at or above a value you set. | A score with a known meaning. |

The picker marks the rules that do not fit the design.

| Conformal alarm policy | Choices | Default |
| --- | --- | --- |
| Betting | Power, simple mixture, simple jumper | Power, epsilon 0.5 |
| Statistic | All-history, restarted, CUSUM, Shiryaev-Roberts | Restarted |
| Threshold | Anytime-valid for the all-history and restarted statistics; a tuning value for CUSUM and Shiryaev-Roberts | 100 |

The share of scores above a boundary counts anomalies too, so it is not a false alarm rate. A method that adapts learns from a lasting problem and soon stops alarming, while the fixed split keeps alarming. **Don't learn from alarms (experimental)** stops detectors that keep learning from learning a score above the boundary.
