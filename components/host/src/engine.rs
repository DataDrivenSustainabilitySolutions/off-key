//! Wasmtime set up for components: no imports, a fuel budget per call, a
//! memory cap, and NaN bits made canonical so replays are deterministic.

use std::path::Path;
use wasmtime::component::{Component as Wasm, Linker, ResourceAny};
use wasmtime::error::{Context, Result, bail, format_err};
use wasmtime::{Config, Engine, ResourceLimiter, Store, Trap};

wasmtime::component::bindgen!({
    world: "component",
    path: "../wit",
});

pub use aberration::component::types::{
    Card, Choices, Failure, IntegerRange, Port, PortType, PortValue, Role, Setting, SettingKind,
    SettingSpec, SettingValue, Shape, Tick,
};

use crate::builtin_remote::{RemoteHost, RemoteInstance};

/// The most memory one component instance may grow to.
const MEMORY_LIMIT: usize = 16 << 20;
/// The most entries a component's tables may hold.
const TABLE_LIMIT: usize = 10_000;
/// Fuel for the calls that are not per tick: describe, init, restore and
/// snapshot.
const SETUP_FUEL: u64 = 100_000_000;

pub enum Host {
    Wasm {
        engine: Engine,
        wasm: Wasm,
        linker: Box<Linker<Limits>>,
        card: Card,
    },
    Remote(RemoteHost),
}

/// Memory and table caps for one instance, over all its memories and
/// tables together, remembering when one was hit during the current call so
/// the stop can be told in plain words.
#[derive(Default)]
pub struct Limits {
    memory: usize,
    table: usize,
    hit: Option<&'static str>,
}

impl ResourceLimiter for Limits {
    fn memory_growing(&mut self, current: usize, desired: usize, _: Option<usize>) -> Result<bool> {
        let total = self.memory - current.min(self.memory) + desired;
        let fits = total <= MEMORY_LIMIT;
        if fits {
            self.memory = total;
        } else {
            self.hit = Some("its 16 MiB of memory");
        }
        Ok(fits)
    }

    fn table_growing(&mut self, current: usize, desired: usize, _: Option<usize>) -> Result<bool> {
        let total = self.table - current.min(self.table) + desired;
        let fits = total <= TABLE_LIMIT;
        if fits {
            self.table = total;
        } else {
            self.hit = Some("its table space");
        }
        Ok(fits)
    }

    fn instances(&self) -> usize {
        8
    }

    fn memories(&self) -> usize {
        8
    }

    fn tables(&self) -> usize {
        8
    }
}

pub enum Running {
    Wasm {
        store: Store<Limits>,
        bindings: Component,
        instance: ResourceAny,
        fuel: u64,
        /// The fuel the last call started with.
        budget: u64,
        outputs: usize,
    },
    Remote(RemoteInstance),
}

/// The Wasmtime engine every component of a run shares: fuel on, NaN bits
/// canonical.
pub fn engine() -> Result<Engine> {
    let mut config = Config::new();
    config.consume_fuel(true);
    config.cranelift_nan_canonicalization(true);
    config.wasm_multi_memory(false);
    config.wasm_memory64(false);
    config.wasm_relaxed_simd(false);
    Engine::new(&config)
}

impl Host {
    pub fn load(engine: &Engine, path: &Path) -> Result<Host> {
        let bytes =
            std::fs::read(path).with_context(|| format!("cannot read {}", path.display()))?;
        Host::compile(engine, &bytes)
            .with_context(|| format!("{} is not a usable component", path.display()))
    }

    /// Compile exactly these bytes, so what was hashed is what runs.
    pub fn compile(engine: &Engine, bytes: &[u8]) -> Result<Host> {
        let engine = engine.clone();
        let wasm = Wasm::new(&engine, bytes).context("it is not a component")?;
        let mut linker = Linker::new(&engine);
        linker.instance("aberration:component/types@0.1.0")?;
        let fuel = SETUP_FUEL;
        let mut store = store(&engine, fuel)?;
        let bindings = instantiate(&mut store, &wasm, &linker)?;
        let card = bindings
            .aberration_component_runtime()
            .call_describe(&mut store)
            .map_err(|error| stopped(error, &store, fuel))?;
        Ok(Host::Wasm {
            engine,
            wasm,
            linker: Box::new(linker),
            card,
        })
    }

    pub fn remote(remote: RemoteHost) -> Host {
        Host::Remote(remote)
    }

    pub fn is_remote(&self) -> bool {
        matches!(self, Host::Remote(_))
    }

    pub fn card(&self) -> &Card {
        match self {
            Host::Wasm { card, .. } => card,
            Host::Remote(remote) => remote.card(),
        }
    }

    pub fn init(&self, settings: &[Setting], fuel: u64) -> Result<Running> {
        match self {
            Host::Wasm { .. } => {
                self.start(fuel, |runtime, store| runtime.call_init(store, settings))
            }
            Host::Remote(remote) => Ok(Running::Remote(remote.init(settings)?)),
        }
    }

    pub fn restore(&self, settings: &[Setting], snapshot: &[u8], fuel: u64) -> Result<Running> {
        match self {
            Host::Wasm { .. } => self.start(fuel, |runtime, store| {
                runtime.call_restore(store, settings, snapshot)
            }),
            Host::Remote(remote) => Ok(Running::Remote(remote.restore(settings, snapshot)?)),
        }
    }

    fn start(
        &self,
        fuel: u64,
        call: impl FnOnce(
            &exports::aberration::component::runtime::Guest,
            &mut Store<Limits>,
        ) -> Result<Result<ResourceAny, Failure>>,
    ) -> Result<Running> {
        let Host::Wasm {
            engine,
            wasm,
            linker,
            card,
        } = self
        else {
            unreachable!("start is only called on Wasm hosts");
        };
        let mut store = store(engine, SETUP_FUEL)?;
        let bindings = instantiate(&mut store, wasm, linker)?;
        let instance = call(bindings.aberration_component_runtime(), &mut store)
            .map_err(|error| stopped(error, &store, SETUP_FUEL))?
            .map_err(refused)?;
        Ok(Running::Wasm {
            store,
            bindings,
            instance,
            fuel,
            budget: SETUP_FUEL,
            outputs: card.outputs.len(),
        })
    }
}

impl Running {
    /// One observation, within the fuel budget for one tick.
    /// Gives one value or none per output port of the card.
    pub fn step(&mut self, tick: &Tick) -> Result<Vec<Option<PortValue>>> {
        match self {
            Running::Wasm {
                store,
                bindings,
                instance,
                fuel,
                budget,
                outputs: expected_outputs,
            } => {
                *budget = *fuel;
                store.data_mut().hit = None;
                store.set_fuel(*fuel)?;
                let runtime = bindings.aberration_component_runtime().instance();
                let outputs = runtime
                    .call_step(&mut *store, *instance, tick)
                    .map_err(|error| stopped(error, store, *fuel))?
                    .map_err(refused)?;
                if outputs.len() != *expected_outputs {
                    bail!(
                        "the component gave {} outputs; its card has {} output ports",
                        outputs.len(),
                        *expected_outputs
                    );
                }
                Ok(outputs)
            }
            Running::Remote(_) => {
                bail!("remote model nodes must be stepped through the graph runner host caller")
            }
        }
    }

    pub fn as_remote_mut(&mut self) -> Option<&mut RemoteInstance> {
        match self {
            Running::Remote(instance) => Some(instance),
            Running::Wasm { .. } => None,
        }
    }

    pub fn snapshot(&mut self) -> Result<Vec<u8>> {
        match self {
            Running::Wasm {
                store,
                bindings,
                instance,
                budget,
                ..
            } => {
                *budget = SETUP_FUEL;
                store.data_mut().hit = None;
                store.set_fuel(SETUP_FUEL)?;
                let runtime = bindings.aberration_component_runtime().instance();
                runtime
                    .call_snapshot(&mut *store, *instance)
                    .map_err(|error| stopped(error, store, SETUP_FUEL))
            }
            Running::Remote(instance) => instance.snapshot(),
        }
    }

    /// Fuel the last call used.
    pub fn used(&self) -> u64 {
        match self {
            Running::Wasm { store, budget, .. } => {
                budget.saturating_sub(store.get_fuel().unwrap_or(0))
            }
            Running::Remote(_) => 0,
        }
    }
}

/// A trap in plain words: running out of fuel or memory is the component's
/// budget, anything else is a crash such as a panic.
fn stopped(error: wasmtime::Error, store: &Store<Limits>, fuel: u64) -> wasmtime::Error {
    if let Some(limit) = store.data().hit {
        return format_err!("the component stopped when it reached {limit}");
    }
    match error.downcast_ref::<Trap>() {
        Some(Trap::OutOfFuel) => {
            format_err!("the component used up its budget of {fuel} fuel for one call")
        }
        Some(trap) => format_err!("the component stopped: {trap}"),
        None => error.context("the component stopped"),
    }
}

fn store(engine: &Engine, fuel: u64) -> Result<Store<Limits>> {
    let mut store = Store::new(engine, Limits::default());
    store.limiter(|limits| limits);
    store.set_fuel(fuel)?;
    Ok(store)
}

fn instantiate(
    store: &mut Store<Limits>,
    wasm: &Wasm,
    linker: &Linker<Limits>,
) -> Result<Component> {
    Component::instantiate(store, wasm, linker)
        .context("the component needs something the host does not give")
}

fn refused(failure: Failure) -> wasmtime::Error {
    format_err!("{} ({})", failure.message, failure.reason)
}
