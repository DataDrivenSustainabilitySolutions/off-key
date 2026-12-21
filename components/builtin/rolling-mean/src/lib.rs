//! The mean of the last n values of a reading.

use aberration_guest::prelude::*;
use std::collections::VecDeque;

#[derive(Serialize, Deserialize)]
pub struct RollingMean {
    size: usize,
    window: VecDeque<f64>,
}

impl Component for RollingMean {
    fn card() -> Card {
        Card {
            title: "Rolling mean".into(),
            description: "The mean of the last n values. Gives nothing until n values \
                          have arrived, then one mean per value. Smooths noise before a \
                          detector looks at the reading."
                .into(),
            role: Role::Transform,
            category: "rolling-mean".into(),
            version: env!("CARGO_PKG_VERSION").into(),
            inputs: vec![port(
                "x",
                "The reading to smooth.",
                PortType::Features,
                Shape::PerFeature,
            )],
            outputs: vec![port(
                "mean",
                "The mean of the last n values of x.",
                PortType::Features,
                Shape::PerFeature,
            )],
            settings: vec![SettingSpec {
                name: "size".into(),
                description: "How many of the latest values the mean covers.".into(),
                kind: SettingKind::Integer(IntegerRange {
                    min: 1,
                    max: 100_000,
                    default: 10,
                }),
            }],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        let size = settings.integer("size") as usize;
        Ok(RollingMean {
            size,
            window: VecDeque::with_capacity(size),
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let Some(x) = input_number(tick, 0)? else {
            return Ok(vec![None]);
        };
        if self.window.len() == self.size {
            self.window.pop_front();
        }
        self.window.push_back(x);
        if self.window.len() < self.size {
            return Ok(vec![None]);
        }
        let n = self.size as f64;
        let value = neumaier_sum(&self.window) / n;
        let value = if value.is_finite() {
            value
        } else {
            self.window.iter().map(|&v| v / n).sum()
        };
        Ok(vec![Some(PortValue::Number(value))])
    }
}

/// A sum that keeps what float addition drops (Neumaier), so values that
/// cancel do not take smaller ones with them.
fn neumaier_sum(values: &VecDeque<f64>) -> f64 {
    let (mut sum, mut carry) = (0.0f64, 0.0f64);
    for &value in values {
        let total = sum + value;
        carry += if sum.abs() >= value.abs() {
            (sum - total) + value
        } else {
            (value - total) + sum
        };
        sum = total;
    }
    sum + carry
}

component!(RollingMean);

#[cfg(test)]
mod tests {
    use super::*;

    fn tick(x: f64) -> Tick {
        Tick {
            time: 0,
            inputs: vec![Some(PortValue::Number(x))],
        }
    }

    fn mean(outputs: Outputs) -> Option<f64> {
        match outputs.into_iter().next().unwrap() {
            Some(PortValue::Number(value)) => Some(value),
            None => None,
            Some(_) => panic!("not a number"),
        }
    }

    fn size(n: i64) -> Settings {
        let given = vec![Setting {
            name: "size".into(),
            value: SettingValue::Integer(n),
        }];
        Settings::check(&RollingMean::card().settings, given).unwrap()
    }

    #[test]
    fn gives_nothing_until_the_window_is_full_then_the_mean() {
        let mut component = RollingMean::init(&size(3)).unwrap();
        let means: Vec<_> = [1.0, 2.0, 3.0, 4.0, 10.0]
            .into_iter()
            .map(|x| mean(component.step(&tick(x)).unwrap()))
            .collect();
        assert_eq!(
            means,
            vec![None, None, Some(2.0), Some(3.0), Some(17.0 / 3.0)]
        );
    }

    #[test]
    fn a_missing_value_leaves_the_window_as_it_was() {
        let mut component = RollingMean::init(&size(2)).unwrap();
        component.step(&tick(1.0)).unwrap();
        let missing = Tick {
            time: 0,
            inputs: vec![None],
        };
        assert_eq!(mean(component.step(&missing).unwrap()), None);
        assert_eq!(mean(component.step(&tick(3.0)).unwrap()), Some(2.0));
    }

    #[test]
    fn large_values_that_cancel_keep_what_is_left() {
        let mut component = RollingMean::init(&size(3)).unwrap();
        let means: Vec<_> = [1e16, 1.0, -1e16]
            .into_iter()
            .map(|x| mean(component.step(&tick(x)).unwrap()))
            .collect();
        assert_eq!(means[2], Some(1.0 / 3.0));
    }

    #[test]
    fn a_size_out_of_range_fails_in_plain_words() {
        let given = vec![Setting {
            name: "size".into(),
            value: SettingValue::Integer(0),
        }];
        let error = Settings::check(&RollingMean::card().settings, given).unwrap_err();
        assert_eq!(error.message, "size is 0; it must be between 1 and 100000");
    }

    #[test]
    fn extreme_finite_values_stay_finite() {
        let mut component = RollingMean::init(&size(3)).unwrap();
        let means: Vec<_> = [1e308, 1e308, 1e308]
            .into_iter()
            .map(|x| mean(component.step(&tick(x)).unwrap()))
            .collect();
        let last = means[2].unwrap();
        assert!(last.is_finite(), "expected finite mean, got {last}");
    }
}
