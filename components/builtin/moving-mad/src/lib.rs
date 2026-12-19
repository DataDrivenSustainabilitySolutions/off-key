//! A robust z-score: how far a value lies from the median of the values
//! before it, in units of their median absolute deviation. A port of
//! aberrant's `MovingMAD`.

use aberration_guest::prelude::*;
use std::collections::VecDeque;

/// Scales the MAD to the standard deviation of a normal distribution.
const MAD_TO_STD: f64 = 1.482602218505602;

#[derive(Serialize, Deserialize)]
pub struct MovingMad {
    window_size: usize,
    warm_up: usize,
    min_mad: f64,
    /// The last values, oldest first.
    window: VecDeque<f64>,
    /// The same values, sorted.
    sorted: Vec<f64>,
    median: f64,
}

impl Component for MovingMad {
    fn card() -> Card {
        Card {
            title: "Moving MAD score".into(),
            description: "Scores each value by how far it lies from the median of the values \
                          before it, divided by 1.4826 times their median absolute deviation \
                          (the modified z-score of Iglewicz and Hoaglin). A few extreme values \
                          in the window barely move it. Gives nothing until warm_up values have \
                          arrived; a gap is skipped."
                .into(),
            role: Role::Model,
            category: "moving-mad".into(),
            version: env!("CARGO_PKG_VERSION").into(),
            inputs: vec![port(
                "x",
                "The reading to score.",
                PortType::Features,
                Shape::PerFeature,
            )],
            outputs: vec![port(
                "score",
                "|x - median| / max(1.4826 * MAD, min_mad) over the window before x; the largest number there is where that overflows.",
                PortType::Score,
                Shape::PerFeature,
            )],
            settings: vec![
                SettingSpec {
                    name: "window_size".into(),
                    description: "How many of the latest values the median and MAD come from."
                        .into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 2,
                        max: 20_000,
                        default: 256,
                    }),
                },
                SettingSpec {
                    name: "warm_up".into(),
                    description: "How many values to see before scoring, from 2 to window_size; \
                                  0 means window_size."
                        .into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 0,
                        max: 20_000,
                        default: 0,
                    }),
                },
                SettingSpec {
                    name: "min_mad".into(),
                    description: "The smallest scaled MAD to divide by, so a window that is \
                                  more than half one value does not divide by zero."
                        .into(),
                    kind: SettingKind::Number(NumberRange {
                        min: 1e-300,
                        max: 1e300,
                        default: 1e-12,
                    }),
                },
            ],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        let window_size = settings.integer("window_size") as usize;
        let warm_up = match settings.integer("warm_up") as usize {
            0 => window_size,
            1 => {
                return Err(failure(
                    "warm-up-too-short",
                    "warm_up is 1; it must be at least 2, or 0 for window_size",
                ));
            }
            n if n > window_size => {
                return Err(failure(
                    "warm-up-too-long",
                    format!("warm_up is {n}; it must not exceed window_size, {window_size}"),
                ));
            }
            n => n,
        };
        Ok(MovingMad {
            window_size,
            warm_up,
            min_mad: settings.number("min_mad"),
            window: VecDeque::with_capacity(window_size),
            sorted: Vec::with_capacity(window_size),
            median: 0.0,
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let Some(x) = input_number(tick, 0)? else {
            return Ok(vec![None]);
        };
        let score = (self.window.len() >= self.warm_up).then(|| self.score(x));
        self.learn_value(x);
        Ok(vec![score.map(PortValue::Number)])
    }
}

impl MovingMad {
    fn score(&self, x: f64) -> f64 {
        let mut deviations: Vec<f64> = self
            .sorted
            .iter()
            .map(|v| (v - self.median).abs())
            .collect();
        let scale = MAD_TO_STD * median(&mut deviations);
        let score = (x - self.median).abs() / scale.max(self.min_mad);
        if score.is_finite() { score } else { f64::MAX }
    }

    fn learn_value(&mut self, x: f64) {
        if self.window.len() == self.window_size {
            let evicted = self.window.pop_front().expect("a full window");
            let at = self.sorted.partition_point(|v| *v < evicted);
            self.sorted.remove(at);
        }
        self.window.push_back(x);
        let at = self.sorted.partition_point(|v| *v <= x);
        self.sorted.insert(at, x);
        let (n, mid) = (self.sorted.len(), self.sorted.len() / 2);
        self.median = if n % 2 == 1 {
            self.sorted[mid]
        } else {
            midpoint(self.sorted[mid - 1], self.sorted[mid])
        };
    }
}

/// The median as numpy gives it: the middle value, or the mean of the two
/// middle values.
fn median(values: &mut [f64]) -> f64 {
    let (n, mid) = (values.len(), values.len() / 2);
    let (below, middle, _) = values.select_nth_unstable_by(mid, f64::total_cmp);
    let middle = *middle;
    if n % 2 == 1 {
        middle
    } else {
        let lower = below.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        midpoint(lower, middle)
    }
}

/// Halfway between two numbers as numpy computes it, `0.5 * (a + b)`, or
/// by halves where the sum would overflow.
fn midpoint(a: f64, b: f64) -> f64 {
    let sum = a + b;
    if sum.is_finite() {
        0.5 * sum
    } else {
        0.5 * a + 0.5 * b
    }
}

component!(MovingMad);

#[cfg(test)]
mod tests {
    use super::*;

    fn detector(window_size: i64, warm_up: i64) -> MovingMad {
        let given = vec![
            Setting {
                name: "window_size".into(),
                value: SettingValue::Integer(window_size),
            },
            Setting {
                name: "warm_up".into(),
                value: SettingValue::Integer(warm_up),
            },
        ];
        MovingMad::init(&Settings::check(&MovingMad::card().settings, given).unwrap()).unwrap()
    }

    fn scores(detector: &mut MovingMad, values: &[f64]) -> Vec<Option<f64>> {
        values
            .iter()
            .map(|&x| {
                let tick = Tick {
                    time: 0,
                    inputs: vec![Some(PortValue::Number(x))],
                };
                match detector.step(&tick).unwrap().remove(0) {
                    Some(PortValue::Number(score)) => Some(score),
                    None => None,
                    Some(_) => panic!("not a number"),
                }
            })
            .collect()
    }

    #[test]
    fn scores_against_the_median_and_mad_of_the_window_before() {
        let mut d = detector(4, 4);
        let got = scores(&mut d, &[1.0, 2.0, 3.0, 4.0, 10.0]);
        assert_eq!(&got[..4], &[None; 4]);
        // Window 1..4: median 2.5, deviations 1.5, 0.5, 0.5, 1.5, MAD 1.
        assert_eq!(got[4], Some(7.5 / MAD_TO_STD));
    }

    #[test]
    fn an_outlier_in_the_window_barely_moves_it() {
        let mut d = detector(5, 5);
        let got = scores(&mut d, &[1.0, 1.1, 0.9, 1000.0, 1.0, 1.05]);
        assert!(got[5].unwrap() < 1.0, "{got:?}");
    }

    #[test]
    fn a_flat_window_divides_by_min_mad() {
        let mut d = detector(3, 3);
        let got = scores(&mut d, &[2.0, 2.0, 2.0, 2.0 + 1e-12]);
        assert!((got[3].unwrap() - 1.0).abs() < 1e-3, "{got:?}");
    }

    #[test]
    fn huge_values_saturate_instead_of_overflowing() {
        let mut d = detector(2, 2);
        let got = scores(&mut d, &[1e308, 1.7e308, -1.7e308]);
        assert_eq!(got[2], Some(f64::MAX));
    }

    #[test]
    fn warm_up_longer_than_the_window_is_refused() {
        let given = vec![
            Setting {
                name: "window_size".into(),
                value: SettingValue::Integer(10),
            },
            Setting {
                name: "warm_up".into(),
                value: SettingValue::Integer(40),
            },
        ];
        let settings = Settings::check(&MovingMad::card().settings, given).unwrap();
        let error = MovingMad::init(&settings).err().unwrap();
        assert_eq!(
            error.message,
            "warm_up is 40; it must not exceed window_size, 10"
        );
    }
}
