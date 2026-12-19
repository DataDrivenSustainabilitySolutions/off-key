//! What a Rust component needs to meet the Aberration component contract.
//!
//! A component is a type that implements [`Component`]: its card, `init` from
//! checked settings, `step` per observation and, if it learns, `learn`. Its
//! state is the type itself, so a snapshot is the type serialised.
//! [`component!`] exports it as a WebAssembly component.
//!
//! ```ignore
//! use aberration_guest::prelude::*;
//!
//! #[derive(Serialize, Deserialize)]
//! struct Double;
//!
//! impl Component for Double {
//!     fn card() -> Card { /* ports and settings */ }
//!     fn init(_: &Settings) -> Result<Self, Failure> { Ok(Double) }
//!     fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
//!         let x = input_number(tick, 0)?;
//!         Ok(vec![x.map(|x| PortValue::Number(2.0 * x))])
//!     }
//! }
//!
//! component!(Double);
//! ```

pub mod bindings {
    wit_bindgen::generate!({
        world: "component",
        path: "../wit",
        pub_export_macro: true,
        export_macro_name: "export_runtime",
        default_bindings_module: "aberration_guest::bindings",
    });
}

mod settings;

pub use bindings::aberration::component::types::{
    Alarm, Card, Choices, Event, Failure, IntegerRange, NumberRange, Port, PortType, PortValue,
    Role, Setting, SettingKind, SettingSpec, SettingValue, Shape, Tick, Verdict,
};
pub use settings::Settings;

/// One entry per output port, in the order of the card.
pub type Outputs = Vec<Option<PortValue>>;

/// Everything a component author needs in one import.
pub mod prelude {
    pub use crate::{
        Alarm, Card, Component, Event, Failure, Outputs, PortType, PortValue, Role, Setting,
        SettingKind, SettingSpec, SettingValue, Settings, Shape, Tick, Verdict, component, failure,
        input_number, input_vector, port,
    };
    pub use crate::{Choices, IntegerRange, NumberRange};
    pub use serde::{Deserialize, Serialize};
}

/// A component: its card, and its state as the type itself.
pub trait Component: Sized + serde::Serialize + serde::de::DeserializeOwned {
    /// The card the composer shows. Must be the same on every call.
    fn card() -> Card;

    /// init(settings) -> state. The settings are already checked against the
    /// card, with defaults filled in.
    fn init(settings: &Settings) -> Result<Self, Failure>;

    /// step(state, inputs) -> (state, outputs), once per observation.
    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure>;

    /// learn(state, inputs, verdict) -> state. Only called when the card
    /// says the component learns.
    fn learn(&mut self, _tick: &Tick, _verdict: Verdict) -> Result<(), Failure> {
        Ok(())
    }
}

/// A failure with a short code and plain words.
pub fn failure(reason: &str, message: impl Into<String>) -> Failure {
    Failure {
        reason: reason.to_string(),
        message: message.into(),
    }
}

/// A port of the card.
pub fn port(name: &str, description: &str, port_type: PortType, shape: Shape) -> Port {
    Port {
        name: name.to_string(),
        description: description.to_string(),
        port_type,
        shape,
    }
}

/// The number on input `index`, or `None` when it has no value this tick.
/// Fails when the input carries something other than a number.
pub fn input_number(tick: &Tick, index: usize) -> Result<Option<f64>, Failure> {
    match tick.inputs.get(index) {
        None | Some(None) => Ok(None),
        Some(Some(PortValue::Number(value))) => Ok(Some(*value)),
        Some(Some(_)) => Err(failure(
            "wrong-input",
            format!("input {index} should carry a number"),
        )),
    }
}

/// The vector on joint input `index`, or `None` when it has no value this
/// tick. Fails when the input carries something other than a vector.
pub fn input_vector(tick: &Tick, index: usize) -> Result<Option<&[f64]>, Failure> {
    match tick.inputs.get(index) {
        None | Some(None) => Ok(None),
        Some(Some(PortValue::Vector(values))) => Ok(Some(values)),
        Some(Some(_)) => Err(failure(
            "wrong-input",
            format!("input {index} should carry a vector"),
        )),
    }
}

/// Runs the contract around a [`Component`]; [`component!`] uses it.
#[doc(hidden)]
pub mod export {
    use super::*;
    use core::cell::RefCell;
    use serde::{Deserialize, Serialize};

    /// The snapshot layout; a change to it is a new number.
    const SNAPSHOT_FORMAT: u8 = 1;

    /// What a snapshot was taken from. It only restores into the same
    /// component version with the same settings.
    #[derive(Serialize, Deserialize, PartialEq)]
    struct Origin {
        format: u8,
        category: String,
        version: String,
        settings: Vec<u8>,
    }

    pub struct Instance<C> {
        state: RefCell<C>,
        inputs: Vec<Port>,
        outputs: Vec<Port>,
        origin: Origin,
    }

    fn origin(card: &Card, settings: &Settings) -> Origin {
        Origin {
            format: SNAPSHOT_FORMAT,
            category: card.category.clone(),
            version: card.version.clone(),
            settings: settings.encode(),
        }
    }

    fn started<C: Component>(card: Card, settings: &Settings, state: C) -> Instance<C> {
        Instance {
            state: RefCell::new(state),
            origin: origin(&card, settings),
            inputs: card.inputs,
            outputs: card.outputs,
        }
    }

    pub fn init<C: Component>(given: Vec<Setting>) -> Result<Instance<C>, Failure> {
        let card = C::card();
        let settings = Settings::check(&card.settings, given)?;
        let state = C::init(&settings)?;
        Ok(started(card, &settings, state))
    }

    pub fn restore<C: Component>(
        given: Vec<Setting>,
        snapshot: Vec<u8>,
    ) -> Result<Instance<C>, Failure> {
        let card = C::card();
        let settings = Settings::check(&card.settings, given)?;
        let bad = |message: String| failure("bad-snapshot", message);
        let (taken, rest): (Origin, &[u8]) =
            postcard::take_from_bytes(&snapshot).map_err(|error| {
                bad(format!(
                    "the snapshot is not one this component gave: {error}"
                ))
            })?;
        let expected = origin(&card, &settings);
        if taken.format != expected.format
            || taken.category != expected.category
            || taken.version != expected.version
        {
            return Err(bad(format!(
                "the snapshot is from {} {}; this is {} {}",
                taken.category, taken.version, expected.category, expected.version
            )));
        }
        if taken.settings != expected.settings {
            return Err(bad("the snapshot was taken with other settings".into()));
        }
        let state = postcard::from_bytes(rest)
            .map_err(|error| bad(format!("the snapshot's state does not fit: {error}")))?;
        Ok(started(card, &settings, state))
    }

    /// Whether a value is what a port of this type and shape carries.
    fn fits(port: &Port, value: &PortValue) -> bool {
        match (port.port_type, value) {
            (PortType::Event, PortValue::Event(_)) | (PortType::Alarm, PortValue::Alarm(_)) => true,
            (PortType::Features, PortValue::Vector(_)) => port.shape == Shape::Joint,
            (PortType::Event | PortType::Alarm, _) => false,
            (PortType::Features, PortValue::Number(_)) => port.shape == Shape::PerFeature,
            (_, PortValue::Number(_)) => true,
            _ => false,
        }
    }

    /// The tick as a component sees it: one entry per input port, each of
    /// its port's kind, with non-finite numbers, and vectors holding one,
    /// made missing.
    fn checked<C>(instance: &Instance<C>, mut tick: Tick) -> Result<Tick, Failure> {
        if tick.inputs.len() != instance.inputs.len() {
            return Err(failure(
                "wrong-inputs",
                format!(
                    "the tick has {} inputs; the card has {} input ports",
                    tick.inputs.len(),
                    instance.inputs.len()
                ),
            ));
        }
        for (port, input) in instance.inputs.iter().zip(tick.inputs.iter_mut()) {
            let finite = match input {
                Some(PortValue::Number(x)) => x.is_finite(),
                Some(PortValue::Vector(xs)) => xs.iter().all(|x| x.is_finite()),
                _ => true,
            };
            if !finite {
                *input = None;
            }
            if let Some(value) = input
                && !fits(port, value)
            {
                return Err(failure(
                    "wrong-input",
                    format!("input {} does not carry what its port takes", port.name),
                ));
            }
        }
        Ok(tick)
    }

    /// One observation. Non-finite input numbers arrive as missing values,
    /// and every value a component gives must fit its port and be finite.
    pub fn step<C: Component>(instance: &Instance<C>, tick: Tick) -> Result<Outputs, Failure> {
        let tick = checked(instance, tick)?;
        let outputs = instance.state.borrow_mut().step(&tick)?;
        let expected = instance.outputs.len();
        if outputs.len() != expected {
            return Err(failure(
                "wrong-outputs",
                format!("gave {} outputs for {expected} ports", outputs.len()),
            ));
        }
        for (port, output) in instance.outputs.iter().zip(&outputs) {
            let Some(value) = output else { continue };
            if !fits(port, value) {
                return Err(failure(
                    "wrong-output",
                    format!("output {} does not carry what its port gives", port.name),
                ));
            }
            let finite = match value {
                PortValue::Number(x) => x.is_finite(),
                PortValue::Vector(xs) => xs.iter().all(|x| x.is_finite()),
                PortValue::Event(event) => event.strength.is_finite(),
                PortValue::Alarm(alarm) => alarm.event.strength.is_finite(),
            };
            if !finite {
                return Err(failure(
                    "not-finite",
                    format!("output {} is not a finite number", port.name),
                ));
            }
        }
        Ok(outputs)
    }

    pub fn learn<C: Component>(
        instance: &Instance<C>,
        tick: Tick,
        verdict: Verdict,
    ) -> Result<(), Failure> {
        let tick = checked(instance, tick)?;
        instance.state.borrow_mut().learn(&tick, verdict)
    }

    pub fn snapshot<C: Component>(instance: &Instance<C>) -> Vec<u8> {
        let mut bytes = postcard::to_allocvec(&instance.origin).expect("origin serialises");
        bytes.extend(postcard::to_allocvec(&*instance.state.borrow()).expect("state serialises"));
        bytes
    }
}

/// Export a [`Component`] type as the crate's WebAssembly component.
#[macro_export]
macro_rules! component {
    ($component:ty) => {
        struct __Export;
        struct __Instance($crate::export::Instance<$component>);

        impl $crate::bindings::exports::aberration::component::runtime::Guest for __Export {
            type Instance = __Instance;

            fn describe() -> $crate::Card {
                <$component as $crate::Component>::card()
            }

            fn init(
                settings: Vec<$crate::Setting>,
            ) -> Result<$crate::bindings::exports::aberration::component::runtime::Instance, $crate::Failure>
            {
                let instance = $crate::export::init::<$component>(settings)?;
                Ok($crate::bindings::exports::aberration::component::runtime::Instance::new(
                    __Instance(instance),
                ))
            }

            fn restore(
                settings: Vec<$crate::Setting>,
                snapshot: Vec<u8>,
            ) -> Result<$crate::bindings::exports::aberration::component::runtime::Instance, $crate::Failure>
            {
                let instance = $crate::export::restore::<$component>(settings, snapshot)?;
                Ok($crate::bindings::exports::aberration::component::runtime::Instance::new(
                    __Instance(instance),
                ))
            }
        }

        impl $crate::bindings::exports::aberration::component::runtime::GuestInstance for __Instance {
            fn step(&self, tick: $crate::Tick) -> Result<$crate::Outputs, $crate::Failure> {
                $crate::export::step(&self.0, tick)
            }

            fn learn(&self, tick: $crate::Tick, verdict: $crate::Verdict) -> Result<(), $crate::Failure> {
                $crate::export::learn(&self.0, tick, verdict)
            }

            fn snapshot(&self) -> Vec<u8> {
                $crate::export::snapshot(&self.0)
            }
        }

        #[cfg(target_arch = "wasm32")]
        $crate::bindings::export_runtime!(__Export with_types_in $crate::bindings);
    };
}
