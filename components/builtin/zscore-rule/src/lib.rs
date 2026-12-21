//! Fires when a value lies too many standard deviations from the values
//! before it.

use aberration_guest::prelude::*;
use std::collections::VecDeque;

#[derive(Serialize, Deserialize)]
pub struct ZscoreRule {
    size: usize,
    threshold: f64,
    direction: Direction,
    window: VecDeque<f64>,
}

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Debug)]
enum Direction {
    Both,
    Above,
    Below,
}

impl Component for ZscoreRule {
    fn card() -> Card {
        Card {
            title: "Z-score rule".into(),
            description: "Compares each value with the n values before it: how many \
                          standard deviations it lies from their mean. Fires when that \
                          is beyond the threshold. Gives nothing until n values have \
                          arrived. After a flat stretch, any change fires."
                .into(),
            role: Role::Rule,
            category: "zscore".into(),
            version: env!("CARGO_PKG_VERSION").into(),
            inputs: vec![port(
                "x",
                "The reading to watch.",
                PortType::Features,
                Shape::PerFeature,
            )],
            outputs: vec![port(
                "fired",
                "An event when x lies beyond the threshold, with its z-score as strength; after a flat stretch the largest number there is.",
                PortType::Event,
                Shape::PerFeature,
            )],
            settings: vec![
                SettingSpec {
                    name: "size".into(),
                    description: "How many earlier values the mean and spread come from.".into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 2,
                        max: 100_000,
                        default: 30,
                    }),
                },
                SettingSpec {
                    name: "threshold".into(),
                    description: "How many standard deviations from the mean count as unusual."
                        .into(),
                    kind: SettingKind::Number(NumberRange {
                        min: 0.0,
                        max: 1000.0,
                        default: 3.0,
                    }),
                },
                SettingSpec {
                    name: "direction".into(),
                    description: "Fire on values above the mean, below it, or both.".into(),
                    kind: SettingKind::Choice(Choices {
                        options: vec!["both".into(), "above".into(), "below".into()],
                        default: "both".into(),
                    }),
                },
            ],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        let size = settings.integer("size") as usize;
        let direction = match settings.choice("direction") {
            "both" => Direction::Both,
            "above" => Direction::Above,
            "below" => Direction::Below,
            other => {
                return Err(failure(
                    "unknown-direction",
                    format!("no direction {other:?}"),
                ));
            }
        };
        Ok(ZscoreRule {
            size,
            threshold: settings.number("threshold"),
            direction,
            window: VecDeque::with_capacity(size),
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let Some(x) = input_number(tick, 0)? else {
            return Ok(vec![None]);
        };
        let fired = if self.window.len() == self.size {
            self.judge(x)
        } else {
            None
        };
        if self.window.len() == self.size {
            self.window.pop_front();
        }
        self.window.push_back(x);
        Ok(vec![fired.map(PortValue::Event)])
    }
}

impl ZscoreRule {
    fn judge(&self, x: f64) -> Option<Event> {
        let (mean, deviation) = mean_and_deviation(&self.window);
        let z = if deviation == 0.0 {
            if x == mean {
                0.0
            } else {
                (if x > mean { 1.0 } else { -1.0 }) * f64::MAX
            }
        } else {
            let raw = (x - mean) / deviation;
            if raw.is_finite() {
                raw
            } else {
                (if x >= mean { 1.0 } else { -1.0 }) * f64::MAX
            }
        };
        let beyond = match self.direction {
            Direction::Both => z.abs() > self.threshold,
            Direction::Above => z > self.threshold,
            Direction::Below => z < -self.threshold,
        };
        if !beyond {
            return None;
        }
        let reason = if deviation == 0.0 {
            format!("x = {x} after {} values that were all {mean}", self.size)
        } else {
            let side = if z > 0.0 { "above" } else { "below" };
            format!(
                "x = {x} is {:.2} standard deviations {side} the mean of the last {} values",
                z.abs(),
                self.size
            )
        };
        Some(Event {
            reason,
            strength: z,
        })
    }
}

/// The mean and sample standard deviation, in two passes so that large
/// values that differ little keep their spread.
fn mean_and_deviation(values: &VecDeque<f64>) -> (f64, f64) {
    let n = values.len() as f64;
    let raw_mean = values.iter().sum::<f64>() / n;
    let mean = if raw_mean.is_finite() {
        raw_mean
    } else {
        values.iter().map(|&v| v / n).sum()
    };
    let squares: f64 = values.iter().map(|v| (v - mean) * (v - mean)).sum();
    if squares.is_finite() {
        return (mean, (squares / (n - 1.0)).sqrt());
    }
    let scale = values
        .iter()
        .map(|v| (v / 2.0 - mean / 2.0).abs())
        .fold(0.0f64, f64::max);
    if scale == 0.0 {
        return (mean, 0.0);
    }
    let scaled: f64 = values
        .iter()
        .map(|v| {
            let d = (v / 2.0 - mean / 2.0) / scale;
            d * d
        })
        .sum();
    let dev = 2.0 * scale * (scaled / (n - 1.0)).sqrt();
    (mean, if dev.is_finite() { dev } else { f64::MAX })
}

component!(ZscoreRule);

#[cfg(test)]
mod tests {
    use super::*;

    fn tick(x: f64) -> Tick {
        Tick {
            time: 0,
            inputs: vec![Some(PortValue::Number(x))],
        }
    }

    fn rule(settings: Vec<(&str, SettingValue)>) -> ZscoreRule {
        let given = settings
            .into_iter()
            .map(|(name, value)| Setting {
                name: name.into(),
                value,
            })
            .collect();
        ZscoreRule::init(&Settings::check(&ZscoreRule::card().settings, given).unwrap()).unwrap()
    }

    fn fired(rule: &mut ZscoreRule, values: &[f64]) -> Vec<Option<f64>> {
        values
            .iter()
            .map(|&x| match rule.step(&tick(x)).unwrap().remove(0) {
                Some(PortValue::Event(event)) => Some(event.strength),
                None => None,
                Some(_) => panic!("not an event"),
            })
            .collect()
    }

    #[test]
    fn fires_on_a_spike_and_not_on_noise() {
        let mut rule = rule(vec![("size", SettingValue::Integer(4))]);
        let strengths = fired(&mut rule, &[1.0, 2.0, 1.0, 2.0, 9.0]);
        assert_eq!(&strengths[..4], &[None; 4]);
        let z = strengths[4].unwrap();
        assert!(
            (z - (9.0 - 1.5) / (1.0f64 / 3.0).sqrt()).abs() < 1e-12,
            "{z}"
        );
    }

    #[test]
    fn direction_above_ignores_drops() {
        let mut rule = rule(vec![
            ("size", SettingValue::Integer(4)),
            ("direction", SettingValue::Choice("above".into())),
        ]);
        assert_eq!(fired(&mut rule, &[1.0, 2.0, 1.0, 2.0, -9.0]), vec![None; 5]);
    }

    #[test]
    fn any_change_after_a_flat_stretch_fires() {
        let mut rule = rule(vec![("size", SettingValue::Integer(3))]);
        let strengths = fired(&mut rule, &[5.0, 5.0, 5.0, 5.0, 5.1]);
        assert_eq!(strengths, vec![None, None, None, None, Some(f64::MAX)]);
    }

    #[test]
    fn an_unknown_direction_is_refused() {
        let given = vec![Setting {
            name: "direction".into(),
            value: SettingValue::Choice("sideways".into()),
        }];
        let error = Settings::check(&ZscoreRule::card().settings, given).unwrap_err();
        assert_eq!(
            error.message,
            "direction is \"sideways\"; it must be one of both, above, below"
        );
    }

    #[test]
    fn extreme_finite_values_produce_finite_strength() {
        let mut r = rule(vec![("size", SettingValue::Integer(3))]);
        let strengths = fired(&mut r, &[-1e308, 1e308, -1e308, 1e308]);
        for s in strengths.into_iter().flatten() {
            assert!(s.is_finite(), "expected finite strength, got {s}");
        }
        let mut tiny_dev = rule(vec![("size", SettingValue::Integer(3))]);
        let extreme = fired(&mut tiny_dev, &[0.0, 0.0, 1e-300, 1e308]);
        let last = extreme[3].unwrap();
        assert!(last.is_finite(), "expected finite strength, got {last}");
    }
}
