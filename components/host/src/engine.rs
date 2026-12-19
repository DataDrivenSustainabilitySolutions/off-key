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
    Card, Failure, Port, PortType, PortValue, Role, Setting, SettingKind, SettingValue, Shape, Tick,
};

/// The most memory one component instance may grow to.
const MEMORY_LIMIT: usize = 16 << 20;
/// The most entries a component's tables may hold.
const TABLE_LIMIT: usize = 10_000;

pub struct Host {
    engine: Engine,
    wasm: Wasm,
    linker: Linker<Limits>,
    card: Card,
}

/// Memory and table caps for one instance, remembering when one was hit so
/// the stop can be told in plain words.
#[derive(Default)]
pub struct Limits {
    hit: Option<&'static str>,
}

impl ResourceLimiter for Limits {
    fn memory_growing(&mut self, _: usize, desired: usize, _: Option<usize>) -> Result<bool> {
        let fits = desired <= MEMORY_LIMIT;
        if !fits {
            self.hit = Some("its 16 MiB of memory");
        }
        Ok(fits)
    }

    fn table_growing(&mut self, _: usize, desired: usize, _: Option<usize>) -> Result<bool> {
        let fits = desired <= TABLE_LIMIT;
        if !fits {
            self.hit = Some("its table space");
        }
        Ok(fits)
    }

    fn instances(&self) -> usize {
        8
    }
}

pub struct Running {
    store: Store<Limits>,
    bindings: Component,
    instance: ResourceAny,
    fuel: u64,
    outputs: usize,
}

impl Host {
    pub fn load(path: &Path) -> Result<Host> {
        let mut config = Config::new();
        config.consume_fuel(true);
        config.cranelift_nan_canonicalization(true);
        let engine = Engine::new(&config)?;
        let wasm = Wasm::from_file(&engine, path)
            .with_context(|| format!("{} is not a component", path.display()))?;
        let mut linker = Linker::new(&engine);
        linker.instance("aberration:component/types@0.1.0")?;
        let fuel = 100_000_000;
        let mut store = store(&engine, fuel)?;
        let bindings = instantiate(&mut store, &wasm, &linker)?;
        let card = bindings
            .aberration_component_runtime()
            .call_describe(&mut store)
            .map_err(|error| stopped(error, &store, fuel))?;
        Ok(Host {
            engine,
            wasm,
            linker,
            card,
        })
    }

    pub fn card(&self) -> &Card {
        &self.card
    }

    pub fn init(&self, settings: &[Setting], fuel: u64) -> Result<Running> {
        self.start(fuel, |runtime, store| runtime.call_init(store, settings))
    }

    pub fn restore(&self, settings: &[Setting], snapshot: &[u8], fuel: u64) -> Result<Running> {
        self.start(fuel, |runtime, store| {
            runtime.call_restore(store, settings, snapshot)
        })
    }

    fn start(
        &self,
        fuel: u64,
        call: impl FnOnce(
            &exports::aberration::component::runtime::Guest,
            &mut Store<Limits>,
        ) -> Result<Result<ResourceAny, Failure>>,
    ) -> Result<Running> {
        let mut store = store(&self.engine, fuel)?;
        let bindings = instantiate(&mut store, &self.wasm, &self.linker)?;
        let instance = call(bindings.aberration_component_runtime(), &mut store)
            .map_err(|error| stopped(error, &store, fuel))?
            .map_err(refused)?;
        Ok(Running {
            store,
            bindings,
            instance,
            fuel,
            outputs: self.card.outputs.len(),
        })
    }
}

impl Running {
    /// One observation, within the fuel budget for one call.
    /// Gives one value or none per output port of the card.
    pub fn step(&mut self, tick: &Tick) -> Result<Vec<Option<PortValue>>> {
        self.store.set_fuel(self.fuel)?;
        let runtime = self.bindings.aberration_component_runtime().instance();
        let outputs = runtime
            .call_step(&mut self.store, self.instance, tick)
            .map_err(|error| stopped(error, &self.store, self.fuel))?
            .map_err(refused)?;
        if outputs.len() != self.outputs {
            bail!(
                "the component gave {} outputs; its card has {} output ports",
                outputs.len(),
                self.outputs
            );
        }
        Ok(outputs)
    }

    pub fn snapshot(&mut self) -> Result<Vec<u8>> {
        self.store.set_fuel(self.fuel)?;
        let runtime = self.bindings.aberration_component_runtime().instance();
        runtime
            .call_snapshot(&mut self.store, self.instance)
            .map_err(|error| stopped(error, &self.store, self.fuel))
    }

    /// Fuel the last call used.
    pub fn used(&self) -> u64 {
        self.fuel - self.store.get_fuel().unwrap_or(0)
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
