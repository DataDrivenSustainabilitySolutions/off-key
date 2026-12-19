//! What this component does, in one line.
//!
//! This template is a transform with a number setting. For an integer or
//! choice setting, an event output or a window of earlier values, see
//! `builtin/zscore-rule`; for a plain rolling window, `builtin/rolling-mean`.

use aberration_guest::prelude::*;

/// The component's whole state between observations. Everything in it is
/// saved in a snapshot, so keep only what `step` needs.
#[derive(Serialize, Deserialize)]
pub struct Template {
    scale: f64,
}

impl Component for Template {
    fn card() -> Card {
        Card {
            title: "Template".into(),
            description: "Multiplies each value by a factor. Replace this with what the \
                          component does, when it gives nothing, and why someone would \
                          use it."
                .into(),
            role: Role::Transform,
            category: "template".into(),
            version: env!("CARGO_PKG_VERSION").into(),
            inputs: vec![port(
                "x",
                "The reading.",
                PortType::Features,
                Shape::PerFeature,
            )],
            outputs: vec![port(
                "y",
                "x times the factor.",
                PortType::Features,
                Shape::PerFeature,
            )],
            settings: vec![SettingSpec {
                name: "factor".into(),
                description: "What each value is multiplied by.".into(),
                kind: SettingKind::Number(NumberRange {
                    min: -1e6,
                    max: 1e6,
                    default: 1.0,
                }),
            }],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        Ok(Template {
            scale: settings.number("factor"),
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let Some(x) = input_number(tick, 0)? else {
            return Ok(vec![None]);
        };
        Ok(vec![Some(PortValue::Number(self.scale * x))])
    }
}

component!(Template);

#[cfg(test)]
mod tests {
    use super::*;

    fn settings(given: Vec<(&str, SettingValue)>) -> Settings {
        let given = given.into_iter().map(|(name, value)| Setting {
            name: name.into(),
            value,
        });
        Settings::check(&Template::card().settings, given.collect()).unwrap()
    }

    #[test]
    fn multiplies_by_the_factor() {
        let settings = settings(vec![("factor", SettingValue::Number(1.0))]);
        let mut component = Template::init(&settings).unwrap();
        let tick = Tick {
            time: 0,
            inputs: vec![Some(PortValue::Number(2.0))],
        };
        assert!(matches!(
            component.step(&tick).unwrap()[..],
            [Some(PortValue::Number(2.0))]
        ));
    }
}
