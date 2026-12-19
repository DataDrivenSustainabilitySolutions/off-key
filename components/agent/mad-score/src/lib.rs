//! Scores how unusual each value is against the values before it, using the
//! median and the median absolute deviation, so outliers in the window matter little.

use aberration_guest::prelude::*;
use std::collections::VecDeque;

/// The component's whole state between observations. Everything in it is
/// saved in a snapshot, so keep only what `step` needs.
#[derive(Serialize, Deserialize)]
pub struct MadScore {
    size: usize,
    window: VecDeque<f64>,
}

impl Component for MadScore {
    fn card() -> Card {
        Card {
            title: "MAD score".into(),
            description: "Scores each value by how far it lies from the median of the \
                          values before it, in robust standard deviations (median absolute \
                          deviation). Outliers in the window barely move it. Gives nothing \
                          until size values have arrived, and nothing when the window does \
                          not vary at all."
                .into(),
            role: Role::Model,
            category: "mad".into(),
            version: env!("CARGO_PKG_VERSION").into(),
            inputs: vec![port(
                "x",
                "The reading to score.",
                PortType::Features,
                Shape::PerFeature,
            )],
            outputs: vec![port(
                "score",
                "How many robust standard deviations x lies from the median of the window.",
                PortType::Score,
                Shape::PerFeature,
            )],
            settings: vec![SettingSpec {
                name: "size".into(),
                description: "How many earlier values the median and spread come from.".into(),
                kind: SettingKind::Integer(IntegerRange {
                    min: 3,
                    max: 100_000,
                    default: 50,
                }),
            }],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        let size = settings.integer("size") as usize;
        Ok(MadScore {
            size,
            window: VecDeque::with_capacity(size),
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let Some(x) = input_number(tick, 0)? else {
            return Ok(vec![None]);
        };
        let score = if self.window.len() == self.size {
            self.score(x)
        } else {
            None
        };
        if self.window.len() == self.size {
            self.window.pop_front();
        }
        self.window.push_back(x);
        Ok(vec![score.map(PortValue::Number)])
    }
}

impl MadScore {
    fn score(&self, x: f64) -> Option<f64> {
        let mut values: Vec<f64> = self.window.iter().copied().collect();
        let center = median(&mut values);
        let mut deviations: Vec<f64> = self.window.iter().map(|v| (v - center).abs()).collect();
        let mad = median(&mut deviations);
        if mad == 0.0 {
            return None;
        }
        Some((x - center).abs() / (1.4826 * mad))
    }
}

/// The median; the mean of the two middle values when there is an even count.
fn median(values: &mut [f64]) -> f64 {
    values.sort_by(f64::total_cmp);
    let n = values.len();
    if n % 2 == 1 {
        values[n / 2]
    } else {
        (values[n / 2 - 1] + values[n / 2]) / 2.0
    }
}

component!(MadScore);

#[cfg(test)]
mod tests {
    use super::*;
    use aberration_guest::{Setting, SettingValue};

    fn run(size: i64, values: &[Option<f64>]) -> Vec<Option<f64>> {
        let given = vec![Setting {
            name: "size".into(),
            value: SettingValue::Integer(size),
        }];
        let settings = Settings::check(&MadScore::card().settings, given).unwrap();
        let mut component = MadScore::init(&settings).unwrap();
        values
            .iter()
            .enumerate()
            .map(|(time, x)| {
                let tick = Tick {
                    time: time as i64,
                    inputs: vec![x.map(PortValue::Number)],
                };
                match component.step(&tick).unwrap().remove(0) {
                    Some(PortValue::Number(score)) => Some(score),
                    None => None,
                    Some(_) => panic!("not a number"),
                }
            })
            .collect()
    }

    #[test]
    fn scores_against_the_median_of_the_window() {
        let values = [Some(1.0), Some(2.0), Some(3.0), Some(4.0), Some(100.0)];
        let scores = run(4, &values);
        assert_eq!(&scores[..4], &[None; 4]);
        // median of 1,2,3,4 is 2.5; deviations 1.5,0.5,0.5,1.5 give MAD 1.0
        let expected = (100.0 - 2.5) / 1.4826;
        assert!((scores[4].unwrap() - expected).abs() < 1e-12);
    }

    #[test]
    fn a_tick_without_a_value_leaves_the_window_alone() {
        let scores = run(3, &[Some(1.0), Some(2.0), None, Some(3.0), Some(10.0)]);
        assert_eq!(scores[2], None);
        assert!(scores[4].is_some());
    }
}
