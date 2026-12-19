use crate::{Failure, Setting, SettingKind, SettingSpec, SettingValue, failure};

/// Settings checked against the card: every setting the card names, of the
/// kind and in the range it states, with defaults for those not given.
#[derive(Debug, Clone)]
pub struct Settings {
    values: Vec<(String, SettingValue)>,
}

impl Settings {
    /// Check given settings against the card's specs. Unknown names, wrong
    /// kinds and values out of range fail with plain words.
    pub fn check(specs: &[SettingSpec], given: Vec<Setting>) -> Result<Settings, Failure> {
        for (index, setting) in given.iter().enumerate() {
            if !specs.iter().any(|spec| spec.name == setting.name) {
                return Err(failure(
                    "unknown-setting",
                    format!("there is no setting called {:?}", setting.name),
                ));
            }
            if given[..index].iter().any(|s| s.name == setting.name) {
                return Err(failure(
                    "duplicate-setting",
                    format!("{} is given more than once", setting.name),
                ));
            }
        }
        let mut values = Vec::with_capacity(specs.len());
        for spec in specs {
            let value = match given.iter().find(|s| s.name == spec.name) {
                Some(setting) => checked(spec, setting.value.clone())?,
                None => checked(spec, default(&spec.kind)).map_err(|error| {
                    failure(
                        "bad-card",
                        format!("the card's default does not fit: {}", error.message),
                    )
                })?,
            };
            values.push((spec.name.clone(), value));
        }
        Ok(Settings { values })
    }

    /// The checked settings as bytes, the same for the same settings.
    pub(crate) fn encode(&self) -> Vec<u8> {
        #[derive(serde::Serialize)]
        enum Stored<'a> {
            Integer(i64),
            Number(u64),
            Boolean(bool),
            Choice(&'a str),
        }
        let stored: Vec<(&str, Stored)> = self
            .values
            .iter()
            .map(|(name, value)| {
                let value = match value {
                    SettingValue::Integer(v) => Stored::Integer(*v),
                    SettingValue::Number(v) => Stored::Number(v.to_bits()),
                    SettingValue::Boolean(v) => Stored::Boolean(*v),
                    SettingValue::Choice(v) => Stored::Choice(v),
                };
                (name.as_str(), value)
            })
            .collect();
        postcard::to_allocvec(&stored).expect("settings serialise")
    }

    fn get(&self, name: &str) -> &SettingValue {
        &self
            .values
            .iter()
            .find(|(key, _)| key == name)
            .unwrap_or_else(|| panic!("the card has no setting called {name:?}"))
            .1
    }

    /// An integer setting the card declares.
    pub fn integer(&self, name: &str) -> i64 {
        match self.get(name) {
            SettingValue::Integer(value) => *value,
            _ => panic!("{name:?} is not an integer setting"),
        }
    }

    /// A number setting the card declares.
    pub fn number(&self, name: &str) -> f64 {
        match self.get(name) {
            SettingValue::Number(value) => *value,
            _ => panic!("{name:?} is not a number setting"),
        }
    }

    /// A yes-or-no setting the card declares.
    pub fn boolean(&self, name: &str) -> bool {
        match self.get(name) {
            SettingValue::Boolean(value) => *value,
            _ => panic!("{name:?} is not a yes-or-no setting"),
        }
    }

    /// A choice setting the card declares.
    pub fn choice(&self, name: &str) -> &str {
        match self.get(name) {
            SettingValue::Choice(value) => value,
            _ => panic!("{name:?} is not a choice setting"),
        }
    }
}

fn default(kind: &SettingKind) -> SettingValue {
    match kind {
        SettingKind::Integer(range) => SettingValue::Integer(range.default),
        SettingKind::Number(range) => SettingValue::Number(range.default),
        SettingKind::Boolean(default) => SettingValue::Boolean(*default),
        SettingKind::Choice(choices) => SettingValue::Choice(choices.default.clone()),
    }
}

fn checked(spec: &SettingSpec, value: SettingValue) -> Result<SettingValue, Failure> {
    let name = &spec.name;
    let out_of_range = |shown: String, min: String, max: String| {
        failure(
            "setting-out-of-range",
            format!("{name} is {shown}; it must be between {min} and {max}"),
        )
    };
    match (&spec.kind, value) {
        (SettingKind::Integer(range), SettingValue::Integer(value)) => {
            if value < range.min || value > range.max {
                return Err(out_of_range(
                    value.to_string(),
                    range.min.to_string(),
                    range.max.to_string(),
                ));
            }
            Ok(SettingValue::Integer(value))
        }
        (SettingKind::Number(range), SettingValue::Number(value)) => {
            if !(value >= range.min && value <= range.max) {
                return Err(out_of_range(
                    value.to_string(),
                    range.min.to_string(),
                    range.max.to_string(),
                ));
            }
            Ok(SettingValue::Number(value))
        }
        (SettingKind::Number(range), SettingValue::Integer(value)) => {
            checked(spec, SettingValue::Number(value as f64)).map_err(|_| {
                out_of_range(
                    value.to_string(),
                    range.min.to_string(),
                    range.max.to_string(),
                )
            })
        }
        (SettingKind::Boolean(_), SettingValue::Boolean(value)) => Ok(SettingValue::Boolean(value)),
        (SettingKind::Choice(choices), SettingValue::Choice(value)) => {
            if !choices.options.contains(&value) {
                return Err(failure(
                    "setting-not-a-choice",
                    format!(
                        "{name} is {value:?}; it must be one of {}",
                        choices.options.join(", ")
                    ),
                ));
            }
            Ok(SettingValue::Choice(value))
        }
        _ => Err(failure(
            "setting-wrong-kind",
            format!("{name} has the wrong kind of value"),
        )),
    }
}
