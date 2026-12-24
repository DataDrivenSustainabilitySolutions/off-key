# Three-phase monitoring

A worked engineering pattern for monitoring the three phase currents of an EV charger (`L1`, `L2`, `L3`)—or any group of readings that share large normal load swings while faults appear as subtle relative imbalances.

## Why monitor co-moving readings together

The three phases of an AC or DC charger carry a shared load. When a vehicle plugs in, when site load management throttles current, or when the battery tapers at high state of charge, all three currents jump or ramp together. That shared movement is the **common mode**: it is large, frequent and completely normal. Watching each phase in isolation forces a univariate detector to treat large swings as ordinary variance, blinding it to subtle faults.

Real hardware and sensor faults break the *relationship* between phases instead: one contactor drops out, a current transformer's gain drifts by a few percent, or one reading freezes while the other two keep moving. That relative departure is the **differential mode**—small compared with a 20 A load step, yet unmistakable once common-mode load changes are factored out.

Dividing each phase by the three-phase mean and subtracting `1` (`x / mean - 1`) cancels shared load steps and leaves pure phase balance: a balanced phase sits near `0`, while a phase carrying 4% extra current reads `+0.04` regardless of total load.

![Top: the three phase currents follow a normal load step, a load-management reduction and an end-of-charge taper while L3 reads 6% high for 20 minutes. Bottom: deviations from the phase mean stay flat across every load change, making the L3 fault stand out cleanly.](../assets/phase-monitoring/common-and-differential.svg)

## Two ways to build it in Aberration

Depending on whether you want a zero-code baseline or domain-exact physical gating, you can build this monitor either from the built-in multivariate scorer or with a small custom Rust component.

### Option 1: Built-in multivariate window scoring

For a fast, no-code setup when the model inference service is enabled:

1. Open **Designs** (`/designs`) and choose the **Multivariate correlation monitor** template from the templates menu (or add `window-scorer@0.1.0` followed by a threshold rule).
2. Configure the graph input with three reading slots (`L1`, `L2`, `L3`) so it emits a width-3 `features` wire into `window-scorer@0.1.0`.
3. Select either `multivariate/pca-reconstruction` (captures linear co-movement along the dominant common-mode axis and scores orthogonal imbalance residuals) or `multivariate/mahalanobis-distance` (scores covariance-normalized distance across the sliding `context` window).
4. Click **Replay on server** against a week of recorded charger telemetry to check the score trace and firing rate, then open **Start monitor** and launch in **Shadow** mode first.

Because `window-scorer@0.1.0` emits per-sensor attributions automatically, any alarm immediately highlights which phase (`L1`, `L2` or `L3`) contributed the largest share of the anomaly score.

### Option 2: Domain-gated phase-deviation component

Chargers spend long stretches idle near `0 A` between sessions (where relative ratios `x / mean - 1` divide by near-zero noise), and some vehicles legitimately draw power on a single phase only. A purpose-built Rust component handles both physics rules cleanly in ~40 lines of code—either written for you in [Chat](agents.md#chat-with-an-agent) (*"Alert me when three-phase balance on `@device:charger-07` drifts while at least two phases carry more than 3 A"*) or authored directly in `components/`:

1. **Gate on active multi-phase charging:** require at least *two* of the three phases to exceed `3 A`:
   ```text
   (l1 > 3.0 && l2 > 3.0) || (l2 > 3.0 && l3 > 3.0) || (l1 > 3.0 && l3 > 3.0)
   ```
   - Idle periods (`0 A` on all phases) and normal single-phase vehicles emit `None` (no score and no false baseline drift).
   - Requiring **two** active phases rather than all three ensures that if one phase drops to `0 A` mid-session while the other two stay loaded, the gate remains open and catches the phase dropout immediately.
2. **Cancel common-mode load:** compute `mean = (l1 + l2 + l3) / 3.0` and the maximum relative phase deviation `max(|l1 / mean - 1|, |l2 / mean - 1|, |l3 / mean - 1|)` (or keep two independent deviation lanes `l1_dev`, `l2_dev`, since `l1_dev + l2_dev + l3_dev = 0` makes the third linearly redundant).
3. **Score and verify:** wire the component's output into `zscore-rule@0.1.0` or `moving-mad@0.1.0` (or emit a calibrated `event` directly when sustained imbalance exceeds the charger's standing tolerance), replay against historical sessions—including synthetic `gain` and `step` faults via `replay_graph`—promote the tested component, and start the monitor.

## Operational tips

- **Include diverse normal load levels when evaluating:** replay across several full charging sessions covering plug-in ramps, load-management throttling and end-of-charge taper before choosing a live threshold. Do not calibrate baseline windows over a period when the charger already has a known fault.
- **Interpreting quiet stretches between sessions:** while a charger sits idle and a gated component emits `None` on each tick, raw telemetry continues arriving without new alarm firings. That is expected behavior, not stalled ingestion.
- **Applying the same pattern elsewhere:**
  - **Three-phase voltages:** apply the same relative-deviation calculation to `V1`, `V2`, `V3` with an undervoltage gate such as `min(V1, V2, V3) > 100` to separate phase unbalance from grid outages.
  - **Pumps, fans and cooling circuits:** bind flow, outlet pressure and pump speed together into `window-scorer@0.1.0` (or a physical affinity-law residual component) so a clogging strainer is caught minutes before outlet pressure leaves its nominal operating band.

See [Composer](composer.md) and [Components](steps.md) for wiring and component promotion details.
