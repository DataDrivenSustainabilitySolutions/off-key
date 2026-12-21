//! Fires when a reading drifts slowly away from its early level (CUSUM).

use aberration_guest::prelude::*;

#[derive(Serialize, Deserialize)]
pub struct CusumDrift {
    warm_up: usize,
    k: f64,
    h: f64,
    /// The warm-up values while they arrive; emptied once the baseline is set.
    seen: Vec<f64>,
    /// The baseline mean and deviation, set once the warm-up is over.
    baseline: Option<(f64, f64)>,
    high: f64,
    low: f64,
}

impl Component for CusumDrift {
    fn card() -> Card {
        Card {
            title: "CUSUM drift".into(),
            description: "Learns the mean and spread of the first values, then adds up how \
                          far each later value lies above or below that mean. Fires when \
                          either sum passes the limit, then starts counting again. Gives \
                          nothing during the warm-up. Catches slow drifts a z-score rule misses."
                .into(),
            role: Role::Rule,
            category: "cusum".into(),
            version: env!("CARGO_PKG_VERSION").into(),
            inputs: vec![port(
                "x",
                "The reading to watch.",
                PortType::Features,
                Shape::PerFeature,
            )],
            outputs: vec![port(
                "drift",
                "An event when x has drifted, with the sum as strength: positive up, negative down.",
                PortType::Event,
                Shape::PerFeature,
            )],
            settings: vec![
                SettingSpec {
                    name: "warm_up".into(),
                    description: "How many first values the mean and spread come from.".into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 2,
                        max: 100_000,
                        default: 60,
                    }),
                },
                SettingSpec {
                    name: "k".into(),
                    description: "How many standard deviations each value may lie from the \
                                  mean before it counts towards a drift."
                        .into(),
                    kind: SettingKind::Number(NumberRange {
                        min: 0.0,
                        max: 100.0,
                        default: 0.5,
                    }),
                },
                SettingSpec {
                    name: "h".into(),
                    description: "How large the sum must grow before the rule fires.".into(),
                    kind: SettingKind::Number(NumberRange {
                        min: 0.0,
                        max: 1000.0,
                        default: 5.0,
                    }),
                },
            ],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        let warm_up = settings.integer("warm_up") as usize;
        Ok(CusumDrift {
            warm_up,
            k: settings.number("k"),
            h: settings.number("h"),
            seen: Vec::with_capacity(warm_up),
            baseline: None,
            high: 0.0,
            low: 0.0,
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let Some(x) = input_number(tick, 0)? else {
            return Ok(vec![None]);
        };
        if !x.is_finite() {
            return Err(failure(
                "not-finite",
                format!("x is {x}, not a finite number"),
            ));
        }
        let Some((mean, deviation)) = self.baseline else {
            self.seen.push(x);
            if self.seen.len() == self.warm_up {
                self.baseline = Some(mean_and_deviation(&self.seen));
                self.seen = Vec::new();
            }
            return Ok(vec![None]);
        };
        let raw_z = (x - mean) / deviation;
        let z = if raw_z.is_finite() {
            raw_z
        } else {
            (if x >= mean { 1.0 } else { -1.0 }) * f64::MAX
        };
        let next_high = (self.high + z - self.k).max(0.0);
        let next_low = (self.low - z - self.k).max(0.0);
        self.high = if next_high.is_finite() {
            next_high
        } else {
            f64::MAX
        };
        self.low = if next_low.is_finite() {
            next_low
        } else {
            f64::MAX
        };
        let event = if self.high > self.h {
            Some(Event {
                reason: format!(
                    "x has drifted up: its excess over the early mean of {mean:.4} adds up to \
                     {:.2} standard deviations",
                    self.high
                ),
                strength: self.high,
            })
        } else if self.low > self.h {
            Some(Event {
                reason: format!(
                    "x has drifted down: its shortfall below the early mean of {mean:.4} adds \
                     up to {:.2} standard deviations",
                    self.low
                ),
                strength: -self.low,
            })
        } else {
            None
        };
        if event.is_some() {
            self.high = 0.0;
            self.low = 0.0;
        }
        Ok(vec![event.map(PortValue::Event)])
    }
}

/// The mean and sample standard deviation; a deviation of 0 becomes 1.
fn mean_and_deviation(values: &[f64]) -> (f64, f64) {
    let n = values.len() as f64;
    let raw_mean = values.iter().sum::<f64>() / n;
    let mean = if raw_mean.is_finite() {
        raw_mean
    } else {
        values.iter().map(|&v| v / n).sum()
    };
    let squares: f64 = values.iter().map(|v| (v - mean) * (v - mean)).sum();
    let deviation = if squares.is_finite() {
        (squares / (n - 1.0)).sqrt()
    } else {
        let scale = values
            .iter()
            .map(|v| (v / 2.0 - mean / 2.0).abs())
            .fold(0.0f64, f64::max);
        if scale == 0.0 {
            0.0
        } else {
            let scaled: f64 = values
                .iter()
                .map(|v| {
                    let d = (v / 2.0 - mean / 2.0) / scale;
                    d * d
                })
                .sum();
            let dev = 2.0 * scale * (scaled / (n - 1.0)).sqrt();
            if dev.is_finite() { dev } else { f64::MAX }
        }
    };
    (mean, if deviation == 0.0 { 1.0 } else { deviation })
}

component!(CusumDrift);
