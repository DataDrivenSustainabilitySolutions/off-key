use aberration_guest::export;
use aberration_guest::prelude::*;

/// Sums what it sees, and gives `x / divisor`.
#[derive(Serialize, Deserialize)]
struct Sum {
    divisor: f64,
    total: f64,
}

impl Component for Sum {
    fn card() -> Card {
        Card {
            title: "Sum".into(),
            description: "Test component.".into(),
            role: Role::Transform,
            category: "sum".into(),
            version: "1".into(),
            inputs: vec![port("x", "", PortType::Features, Shape::PerFeature)],
            outputs: vec![
                port("total", "", PortType::Features, Shape::PerFeature),
                port("ratio", "", PortType::Features, Shape::PerFeature),
            ],
            settings: vec![SettingSpec {
                name: "divisor".into(),
                description: "".into(),
                kind: SettingKind::Number(NumberRange {
                    min: -10.0,
                    max: 10.0,
                    default: 1.0,
                }),
            }],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        Ok(Sum {
            divisor: settings.number("divisor"),
            total: 0.0,
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let Some(x) = input_number(tick, 0)? else {
            return Ok(vec![None, None]);
        };
        self.total += x;
        Ok(vec![
            Some(PortValue::Number(self.total)),
            Some(PortValue::Number(x / self.divisor)),
        ])
    }
}

fn divisor(value: f64) -> Vec<Setting> {
    vec![Setting {
        name: "divisor".into(),
        value: SettingValue::Number(value),
    }]
}

fn tick(x: f64) -> Tick {
    Tick {
        time: 0,
        inputs: vec![Some(PortValue::Number(x))],
    }
}

fn total(outputs: &Outputs) -> Option<f64> {
    match outputs[0] {
        Some(PortValue::Number(x)) => Some(x),
        _ => None,
    }
}

#[test]
fn a_restored_instance_goes_on_where_the_snapshot_was_taken() {
    let instance = export::init::<Sum>(divisor(2.0)).unwrap();
    export::step(&instance, tick(1.0)).unwrap();
    export::step(&instance, tick(2.0)).unwrap();
    let restored = export::restore::<Sum>(divisor(2.0), export::snapshot(&instance)).unwrap();
    let outputs = export::step(&restored, tick(4.0)).unwrap();
    assert_eq!(total(&outputs), Some(7.0));
}

#[test]
fn a_snapshot_only_restores_with_the_settings_it_was_taken_with() {
    let instance = export::init::<Sum>(divisor(2.0)).unwrap();
    let error = export::restore::<Sum>(divisor(3.0), export::snapshot(&instance))
        .err()
        .unwrap();
    assert_eq!(error.message, "the snapshot was taken with other settings");
    let defaults = export::restore::<Sum>(vec![], export::snapshot(&instance));
    assert!(defaults.is_err());
}

#[test]
fn bytes_that_are_not_a_snapshot_are_refused() {
    let error = export::restore::<Sum>(vec![], vec![7, 1, 2]).err().unwrap();
    assert_eq!(error.reason, "bad-snapshot");
}

#[test]
fn a_reading_that_is_not_finite_arrives_as_missing() {
    let instance = export::init::<Sum>(vec![]).unwrap();
    let outputs = export::step(&instance, tick(f64::NAN)).unwrap();
    assert!(outputs.iter().all(Option::is_none));
    let outputs = export::step(&instance, tick(1.0)).unwrap();
    assert_eq!(total(&outputs), Some(1.0));
}

#[test]
fn an_output_that_is_not_finite_fails_the_step() {
    let instance = export::init::<Sum>(divisor(0.0)).unwrap();
    let error = export::step(&instance, tick(1.0)).err().unwrap();
    assert_eq!(error.message, "output 1 is not a finite number");
}

#[test]
fn a_setting_given_twice_is_refused() {
    let mut given = divisor(2.0);
    given.extend(divisor(3.0));
    let error = export::init::<Sum>(given).err().unwrap();
    assert_eq!(error.message, "divisor is given more than once");
}

#[test]
fn a_default_outside_its_own_range_is_a_bad_card() {
    let spec = SettingSpec {
        name: "size".into(),
        description: "".into(),
        kind: SettingKind::Integer(IntegerRange {
            min: 1,
            max: 10,
            default: 0,
        }),
    };
    let error = Settings::check(&[spec], vec![]).unwrap_err();
    assert_eq!(error.reason, "bad-card");
}
