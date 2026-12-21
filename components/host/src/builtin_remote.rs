//! Host-backed remote model components (such as Timestral pretrained forecasters).
//!
//! Unlike WebAssembly components, remote model nodes hold only a small sliding
//! context buffer and forecast cache inside `aberration-host` and ask the parent
//! process (RADAR or the replay sandbox) to run inference over stdio JSON-RPC.
//! This keeps `aberration-host` network-isolated (`unshare --net`) and free of
//! HTTP/ML crate dependencies while allowing mixed `Wasm -> Remote -> Wasm` DAGs
//! with exact snapshotting and batched offline replay.

use std::collections::VecDeque;
use std::io::{BufRead, Write};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use wasmtime::error::{Context, Result, bail, format_err};

use crate::engine::{
    Card, Choices, IntegerRange, Port, PortType, PortValue, Role, Setting, SettingKind,
    SettingSpec, SettingValue, Shape,
};
use crate::graph;
use crate::replay::card_json;

pub const TIMESTRAL_NAME: &str = "timestral-forecaster";
pub const TIMESTRAL_VERSION: &str = "0.1.0";
/// Maximum windows sent in one batched `/v1/forecast` host call.
pub const MAX_FORECAST_BATCH: usize = 64;

pub const TIMESTRAL_MODELS: &[&str] = &[
    "mistralai/Timestral-5M",
    "mistralai/Timestral-28M",
    "mistralai/Timestral-123M",
    "mistralai/Timestral-209M",
    "seasonal-naive",
];

const INTERVAL_OPTIONS: &[&str] = &["80%", "90%", "98%"];

/// A single cached forecast step emitted for one future tick.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ForecastStep {
    pub lead: usize,
    pub expected: f64,
    pub lower: f64,
    pub upper: f64,
}

/// Maximum future forecast steps emitted in sideband evidence per tick.
pub const MAX_ISSUED_FUTURE_POINTS: usize = 64;

/// Sideband forecast evidence emitted alongside a tick's port values.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ForecastRecord {
    pub node: String,
    pub lane: usize,
    pub lead: usize,
    pub expected: f64,
    pub lower: f64,
    pub upper: f64,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub future: Vec<ForecastStep>,
}

/// Successful batched forecast reply from the parent process.
#[derive(Clone, Debug)]
pub struct ForecastReply {
    pub levels: Vec<f64>,
    pub quantiles: Vec<Vec<Vec<f64>>>,
}

/// Outcome of a host inference call.
#[derive(Clone, Debug)]
pub enum CallOutcome<T> {
    Ok(T),
    /// Transient unavailability (e.g. weights downloading, timeout): skip scoring this tick.
    Retryable,
    /// Permanent misconfiguration or bad request: stop the graph with a plain error.
    Fatal(String),
}

/// Bridge from `aberration-host` to the parent process's inference service client.
pub trait HostCaller {
    fn forecast(
        &mut self,
        model: &str,
        horizon: usize,
        series: &[Vec<Option<f64>>],
    ) -> CallOutcome<ForecastReply>;
}

/// Default caller used when no host-call channel is enabled.
pub struct DisabledHostCaller;

impl HostCaller for DisabledHostCaller {
    fn forecast(
        &mut self,
        model: &str,
        _horizon: usize,
        _series: &[Vec<Option<f64>>],
    ) -> CallOutcome<ForecastReply> {
        CallOutcome::Fatal(format!(
            "remote model {model:?} requires a host-call channel (--host-calls or stream mode)"
        ))
    }
}

/// Newline-delimited JSON-RPC caller over stdin/stdout pipes.
pub struct StdioHostCaller<'a, R: BufRead, W: Write> {
    reader: &'a mut R,
    writer: &'a mut W,
}

impl<'a, R: BufRead, W: Write> StdioHostCaller<'a, R, W> {
    pub fn new(reader: &'a mut R, writer: &'a mut W) -> Self {
        Self { reader, writer }
    }
}

#[derive(Deserialize)]
struct ForecastRpcResponse {
    ok: bool,
    #[serde(default)]
    levels: Vec<f64>,
    #[serde(default)]
    quantiles: Vec<Vec<Vec<f64>>>,
    #[serde(default)]
    error: Option<String>,
    #[serde(default)]
    retryable: bool,
}

impl<R: BufRead, W: Write> HostCaller for StdioHostCaller<'_, R, W> {
    fn forecast(
        &mut self,
        model: &str,
        horizon: usize,
        series: &[Vec<Option<f64>>],
    ) -> CallOutcome<ForecastReply> {
        let request = json!({
            "call": "forecast",
            "model": model,
            "horizon": horizon,
            "series": series,
        });
        if let Err(error) = writeln!(self.writer, "{request}").and_then(|()| self.writer.flush()) {
            return CallOutcome::Fatal(format!("failed to send forecast host call: {error}"));
        }
        let mut line = String::new();
        loop {
            line.clear();
            match self.reader.read_line(&mut line) {
                Ok(0) => {
                    return CallOutcome::Fatal(
                        "parent closed stdin while waiting for forecast host reply".into(),
                    );
                }
                Ok(_) if line.trim().is_empty() => continue,
                Ok(_) => break,
                Err(error) => {
                    return CallOutcome::Fatal(format!(
                        "failed reading forecast host reply: {error}"
                    ));
                }
            }
        }
        let reply: ForecastRpcResponse = match serde_json::from_str(&line) {
            Ok(parsed) => parsed,
            Err(error) => {
                return CallOutcome::Fatal(format!("invalid forecast host reply JSON: {error}"));
            }
        };
        if !reply.ok {
            if reply.retryable {
                return CallOutcome::Retryable;
            }
            let reason = reply
                .error
                .unwrap_or_else(|| "forecast host call failed".to_string());
            return CallOutcome::Fatal(reason);
        }
        CallOutcome::Ok(ForecastReply {
            levels: reply.levels,
            quantiles: reply.quantiles,
        })
    }
}

/// Static specification of one host-backed remote model component.
#[derive(Clone)]
pub struct RemoteHost {
    pub name: &'static str,
    pub card: Card,
    pub digest: String,
}

impl RemoteHost {
    pub fn card(&self) -> &Card {
        &self.card
    }

    pub fn digest(&self) -> &str {
        &self.digest
    }

    pub fn init(&self, settings: &[Setting]) -> Result<RemoteInstance> {
        let config = ForecastConfig::from_settings(settings)?;
        Ok(RemoteInstance::new(config))
    }

    pub fn restore(&self, settings: &[Setting], snapshot: &[u8]) -> Result<RemoteInstance> {
        let config = ForecastConfig::from_settings(settings)?;
        RemoteInstance::restore(config, snapshot)
    }
}

/// Look up a built-in host-backed component by name (without `@version`).
pub fn lookup(name: &str) -> Option<RemoteHost> {
    match name {
        TIMESTRAL_NAME => Some(timestral_host()),
        _ => None,
    }
}

/// Describe every built-in host-backed component as canonical JSON.
pub fn builtins_json() -> Vec<Value> {
    let host = timestral_host();
    vec![json!({
        "component": format!("{}@{}", host.name, host.card.version),
        "name": host.name,
        "version": host.card.version,
        "digest": host.digest,
        "runtime": "remote-forecast",
        "card": card_json(&host.card),
    })]
}

pub fn timestral_host() -> RemoteHost {
    let card = Card {
        title: "Timestral forecaster".into(),
        description: "Pretrained quantile forecaster served by the forecast sidecar. Caches multi-step forecasts on a stride to keep CPU usage bounded and scores how far each reading misses the forecast band.".into(),
        role: Role::Model,
        category: "pretrained-forecaster".into(),
        version: TIMESTRAL_VERSION.into(),
        inputs: vec![Port {
            name: "x".into(),
            description: "Reading or feature series to forecast and score.".into(),
            port_type: PortType::Features,
            shape: Shape::PerFeature,
        }],
        outputs: vec![
            Port {
                name: "score".into(),
                description: "Distance from the forecast median in half-band widths (0 at median, 1 at interval edge, >1 outside).".into(),
                port_type: PortType::Score,
                shape: Shape::PerFeature,
            },
            Port {
                name: "residual".into(),
                description: "Signed forecast error (observed minus forecast median) for downstream calibration, smoothing, or rules.".into(),
                port_type: PortType::Features,
                shape: Shape::PerFeature,
            },
            Port {
                name: "expected".into(),
                description: "Forecast median value for each input feature.".into(),
                port_type: PortType::Features,
                shape: Shape::PerFeature,
            },
        ],
        settings: vec![
            SettingSpec {
                name: "model".into(),
                description: "Pretrained checkpoint or baseline served by the forecast service.".into(),
                kind: SettingKind::Choice(Choices {
                    options: TIMESTRAL_MODELS.iter().map(|s| (*s).to_string()).collect(),
                    default: TIMESTRAL_MODELS[0].to_string(),
                }),
            },
            SettingSpec {
                name: "context".into(),
                description: "Number of recent readings kept as forecast context.".into(),
                kind: SettingKind::Integer(IntegerRange {
                    min: 16,
                    max: 2048,
                    default: 128,
                }),
            },
            SettingSpec {
                name: "horizon".into(),
                description: "Future steps forecasted per call and cached across ticks.".into(),
                kind: SettingKind::Integer(IntegerRange {
                    min: 1,
                    max: 128,
                    default: 16,
                }),
            },
            SettingSpec {
                name: "stride".into(),
                description: "Ticks between forecast refreshes (capped at horizon).".into(),
                kind: SettingKind::Integer(IntegerRange {
                    min: 1,
                    max: 128,
                    default: 16,
                }),
            },
            SettingSpec {
                name: "interval".into(),
                description: "Quantile band used to normalize scores and draw forecast bounds.".into(),
                kind: SettingKind::Choice(Choices {
                    options: INTERVAL_OPTIONS.iter().map(|s| (*s).to_string()).collect(),
                    default: "90%".to_string(),
                }),
            },
        ],
        learns: false,
    };
    let canonical_card = graph::canonical(&card_json(&card));
    let digest = graph::sha256(canonical_card.as_bytes());
    RemoteHost {
        name: TIMESTRAL_NAME,
        card,
        digest,
    }
}

#[derive(Clone, Debug)]
pub struct ForecastConfig {
    pub model: String,
    pub context: usize,
    pub horizon: usize,
    pub stride: usize,
    pub min_context: usize,
    pub low_q: f64,
    pub high_q: f64,
}

impl ForecastConfig {
    fn from_settings(settings: &[Setting]) -> Result<Self> {
        let mut model = TIMESTRAL_MODELS[0].to_string();
        let mut context: i64 = 128;
        let mut horizon: i64 = 16;
        let mut stride: i64 = 16;
        let mut interval = "90%".to_string();

        for setting in settings {
            match (setting.name.as_str(), &setting.value) {
                ("model", SettingValue::Choice(v)) => model = v.clone(),
                ("context", SettingValue::Integer(v)) => context = *v,
                ("horizon", SettingValue::Integer(v)) => horizon = *v,
                ("stride", SettingValue::Integer(v)) => stride = *v,
                ("interval", SettingValue::Choice(v)) => interval = v.clone(),
                (other, _) => bail!("unknown or invalid setting {other:?} for {TIMESTRAL_NAME}"),
            }
        }
        if !TIMESTRAL_MODELS.contains(&model.as_str()) {
            bail!("unsupported forecast model {model:?}");
        }
        if !(16..=2048).contains(&context) {
            bail!("context must be between 16 and 2048, got {context}");
        }
        if !(1..=128).contains(&horizon) {
            bail!("horizon must be between 1 and 128, got {horizon}");
        }
        if !(1..=128).contains(&stride) {
            bail!("stride must be between 1 and 128, got {stride}");
        }
        let (low_q, high_q) = match interval.as_str() {
            "80%" => (0.10, 0.90),
            "90%" => (0.05, 0.95),
            "98%" => (0.01, 0.99),
            other => bail!("interval must be 80%, 90% or 98%, got {other:?}"),
        };
        let context = context as usize;
        let horizon = horizon as usize;
        let stride = (stride as usize).min(horizon);
        Ok(Self {
            model,
            context,
            horizon,
            stride,
            min_context: context.min(16),
            low_q,
            high_q,
        })
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct RemoteSnapshot {
    format: u32,
    history: Vec<Option<f64>>,
    pending: Vec<ForecastStep>,
    ticks_since_forecast: usize,
}

/// Live state for one lane of a remote forecaster node.
#[derive(Clone, Debug)]
pub struct RemoteInstance {
    config: ForecastConfig,
    history: VecDeque<Option<f64>>,
    pending: VecDeque<ForecastStep>,
    ticks_since_forecast: usize,
}

impl RemoteInstance {
    pub fn new(config: ForecastConfig) -> Self {
        let cap = config.context;
        Self {
            config,
            history: VecDeque::with_capacity(cap),
            pending: VecDeque::new(),
            ticks_since_forecast: 0,
        }
    }

    pub fn config(&self) -> &ForecastConfig {
        &self.config
    }

    pub fn snapshot(&self) -> Result<Vec<u8>> {
        let state = RemoteSnapshot {
            format: 1,
            history: self.history.iter().copied().collect(),
            pending: self.pending.iter().cloned().collect(),
            ticks_since_forecast: self.ticks_since_forecast,
        };
        serde_json::to_vec(&state).context("failed to serialize remote model snapshot")
    }

    pub fn restore(config: ForecastConfig, bytes: &[u8]) -> Result<Self> {
        let state: RemoteSnapshot =
            serde_json::from_slice(bytes).context("cannot decode remote model snapshot")?;
        if state.format != 1 {
            bail!("unsupported remote model snapshot format {}", state.format);
        }
        let mut history = VecDeque::with_capacity(config.context);
        let skip = state.history.len().saturating_sub(config.context);
        for item in state.history.into_iter().skip(skip) {
            history.push_back(item.filter(|x| x.is_finite()));
        }
        let pending: VecDeque<ForecastStep> = state
            .pending
            .into_iter()
            .take(config.horizon)
            .filter(|s| s.expected.is_finite() && s.lower.is_finite() && s.upper.is_finite())
            .collect();
        Ok(Self {
            config,
            history,
            pending,
            ticks_since_forecast: state.ticks_since_forecast,
        })
    }

    /// Whether this lane needs a new forecast before scoring the incoming tick.
    pub fn needs_forecast(&self) -> bool {
        let finite = self.history.iter().filter(|v| v.is_some()).count();
        if finite < self.config.min_context {
            return false;
        }
        self.pending.is_empty() || self.ticks_since_forecast >= self.config.stride
    }

    /// Current causal context window (only readings from ticks strictly before now).
    pub fn window(&self) -> Vec<Option<f64>> {
        self.history.iter().copied().collect()
    }

    /// Install a freshly returned `horizon`-step quantile forecast into the cache.
    pub fn apply_forecast(&mut self, levels: &[f64], step_quantiles: &[Vec<f64>]) -> Result<()> {
        if step_quantiles.is_empty() {
            bail!("forecast service returned zero horizon steps");
        }
        let mut next = VecDeque::with_capacity(step_quantiles.len());
        for (idx, qs) in step_quantiles.iter().enumerate() {
            if qs.len() != levels.len() || levels.is_empty() {
                bail!(
                    "forecast step {idx} has {} quantiles for {} levels",
                    qs.len(),
                    levels.len()
                );
            }
            let expected = quantile_at(levels, qs, 0.50)?;
            let lower = quantile_at(levels, qs, self.config.low_q)?;
            let upper = quantile_at(levels, qs, self.config.high_q)?;
            if !expected.is_finite() || !lower.is_finite() || !upper.is_finite() {
                bail!("forecast service returned non-finite quantile values");
            }
            let (lower, upper) = if lower <= upper {
                (lower, upper)
            } else {
                (upper, lower)
            };
            next.push_back(ForecastStep {
                lead: idx + 1,
                expected,
                lower,
                upper,
            });
        }
        self.pending = next;
        self.ticks_since_forecast = 0;
        Ok(())
    }

    /// Remaining cached look-ahead steps relative to the tick that just finished.
    pub fn future_steps(&self) -> Vec<ForecastStep> {
        self.pending
            .iter()
            .take(MAX_ISSUED_FUTURE_POINTS)
            .enumerate()
            .map(|(idx, step)| ForecastStep {
                lead: idx + 1,
                expected: step.expected,
                lower: step.lower,
                upper: step.upper,
            })
            .collect()
    }

    /// Score the current observation against the cached causal forecast, then append it to history.
    pub fn advance(
        &mut self,
        observed: Option<f64>,
    ) -> (Vec<Option<PortValue>>, Option<ForecastStep>) {
        let observed = observed.filter(|x| x.is_finite());
        let step = self.pending.pop_front();
        let (score, residual, expected_out, evidence) = match (observed, step) {
            (Some(y), Some(fc)) => {
                let scale = ((fc.upper - fc.lower) * 0.5)
                    .max(1e-6 * fc.expected.abs().max(1.0))
                    .max(1e-9);
                let score = (y - fc.expected).abs() / scale;
                let residual = y - fc.expected;
                let score_val = if score.is_finite() {
                    Some(PortValue::Number(score))
                } else {
                    None
                };
                let residual_val = if residual.is_finite() {
                    Some(PortValue::Number(residual))
                } else {
                    None
                };
                let expected_val = if fc.expected.is_finite() {
                    Some(PortValue::Number(fc.expected))
                } else {
                    None
                };
                (score_val, residual_val, expected_val, Some(fc))
            }
            (None, Some(fc)) => {
                let expected_val = if fc.expected.is_finite() {
                    Some(PortValue::Number(fc.expected))
                } else {
                    None
                };
                (None, None, expected_val, None)
            }
            _ => (None, None, None, None),
        };
        if self.history.len() >= self.config.context {
            self.history.pop_front();
        }
        self.history.push_back(observed);
        self.ticks_since_forecast += 1;
        (vec![score, residual, expected_out], evidence)
    }

    /// Simulate one tick during dry-schedule planning (batch replay): returns the context
    /// window if this tick triggers a forecast call, and advances the ring buffer & cadence.
    pub fn plan_tick(&mut self, observed: Option<f64>) -> Option<Vec<Option<f64>>> {
        let trigger = if self.needs_forecast() {
            let win = self.window();
            // Pretend a full horizon forecast was installed so cadence matches exact runtime.
            self.pending.clear();
            for lead in 1..=self.config.horizon {
                self.pending.push_back(ForecastStep {
                    lead,
                    expected: 0.0,
                    lower: 0.0,
                    upper: 0.0,
                });
            }
            self.ticks_since_forecast = 0;
            Some(win)
        } else {
            None
        };
        let _ = self.advance(observed);
        trigger
    }
}

fn quantile_at(levels: &[f64], qs: &[f64], target: f64) -> Result<f64> {
    if levels.is_empty() || levels.len() != qs.len() {
        return Err(format_err!("mismatched quantile levels and values"));
    }
    if target <= levels[0] {
        return Ok(qs[0]);
    }
    let last = levels.len() - 1;
    if target >= levels[last] {
        return Ok(qs[last]);
    }
    for i in 0..last {
        let l0 = levels[i];
        let l1 = levels[i + 1];
        if (target - l0).abs() <= 1e-9 {
            return Ok(qs[i]);
        }
        if target >= l0 && target <= l1 {
            let span = l1 - l0;
            if span <= 0.0 {
                return Ok(qs[i]);
            }
            let frac = (target - l0) / span;
            return Ok(qs[i] + frac * (qs[i + 1] - qs[i]));
        }
    }
    Ok(qs[last])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn timestral_digest_is_deterministic_sha256() {
        let a = timestral_host();
        let b = timestral_host();
        assert_eq!(a.digest, b.digest);
        assert!(a.digest.starts_with("sha256:"));
        assert_eq!(a.digest.len(), 7 + 64);
    }

    #[test]
    fn remote_instance_scores_causally_and_roundtrips_snapshot() {
        let host = timestral_host();
        let settings = vec![
            Setting {
                name: "context".into(),
                value: SettingValue::Integer(16),
            },
            Setting {
                name: "horizon".into(),
                value: SettingValue::Integer(4),
            },
            Setting {
                name: "stride".into(),
                value: SettingValue::Integer(4),
            },
        ];
        let mut inst = host.init(&settings).unwrap();
        for i in 0..16 {
            assert!(!inst.needs_forecast());
            let (out, fc) = inst.advance(Some(10.0 + i as f64));
            assert_eq!(out.len(), 3);
            assert!(out.iter().all(Option::is_none));
            assert!(fc.is_none());
        }
        assert!(inst.needs_forecast());
        assert_eq!(inst.window().len(), 16);

        // Apply a 4-step forecast: median=26, band=[24, 28] (half-width=2).
        let levels = vec![0.05, 0.50, 0.95];
        let quantiles = vec![
            vec![24.0, 26.0, 28.0],
            vec![25.0, 27.0, 29.0],
            vec![26.0, 28.0, 30.0],
            vec![27.0, 29.0, 31.0],
        ];
        inst.apply_forecast(&levels, &quantiles).unwrap();

        // Snapshot and restore mid-horizon; next tick must match identically.
        let snap = inst.snapshot().unwrap();
        let mut restored = host.restore(&settings, &snap).unwrap();

        // Observed 30.0 vs expected 26.0 with half-width 2.0 => score 2.0, residual 4.0, expected 26.0.
        let (out1, fc1) = inst.advance(Some(30.0));
        let (out2, fc2) = restored.advance(Some(30.0));
        assert_eq!(fc1, fc2);
        match (&out1[0], &out2[0]) {
            (Some(PortValue::Number(s1)), Some(PortValue::Number(s2))) => {
                assert!((s1 - 2.0).abs() < 1e-9);
                assert_eq!(s1.to_bits(), s2.to_bits());
            }
            other => panic!("expected identical scores of 2.0, got {other:?}"),
        }
        match (&out1[1], &out2[1], &out1[2], &out2[2]) {
            (
                Some(PortValue::Number(r1)),
                Some(PortValue::Number(r2)),
                Some(PortValue::Number(e1)),
                Some(PortValue::Number(e2)),
            ) => {
                assert!((r1 - 4.0).abs() < 1e-9);
                assert_eq!(r1.to_bits(), r2.to_bits());
                assert!((e1 - 26.0).abs() < 1e-9);
                assert_eq!(e1.to_bits(), e2.to_bits());
            }
            other => panic!("expected residual 4.0 and expected 26.0, got {other:?}"),
        }
        assert_eq!(fc1.unwrap().lead, 1);

        // Remaining 3 steps are projected ahead as leads 1..=3 relative to this tick.
        let future = inst.future_steps();
        assert_eq!(future.len(), 3);
        assert_eq!(future[0].lead, 1);
        assert_eq!(future[0].expected, 27.0);
        assert_eq!(future[2].lead, 3);
        assert_eq!(future[2].expected, 29.0);
        assert_eq!(future, restored.future_steps());
    }
}
