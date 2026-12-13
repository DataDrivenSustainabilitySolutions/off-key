"""Deterministic lightweight compilation of saved monitoring graphs."""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import ValidationError

from ..schemas.pipeline_versions import (
    FIXED_THRESHOLD,
    RULE_DETECTOR,
    component_learning,
    streams,
)
from ..schemas.pipelines import (
    MAX_DETECTORS,
    MAX_PIPELINE_EXECUTION_BYTES,
    IssueFix,
    PipelineComponent,
    PipelineDefinition,
    PipelineEdge,
    PipelineIssue,
    PipelineNode,
    PipelineValidation,
)
from ..utils.json_budget import fits_json_budget
from .adaptive import MODEL_IDS, POINT_DETECTORS, detector_warmup
from .pipeline_calibration import (
    CALIBRATORS,
    EXCEEDANCE_RULE,
    automatic_window,
    calibrator_id,
    minimum_window,
)
from .pipeline_catalog import pipeline_components
from .pipeline_combine import VALUE_CHECKED, value_issues
from .pipeline_digest import digest
from .pipeline_features import (
    Columns,
    adaptive_input_errors,
    node_features,
)
from .pipeline_fields import parameter_path
from .pipeline_formula import FormulaError
from .pipeline_parameters import fusion_mode, normalized_parameters
from .pipeline_prepare import (
    LANE_COMPONENTS,
    MAX_WINDOW_VALUES,
    PREPARE_COMPONENTS,
    kernel,
)
from .pipeline_scope import LEARNED_COMPONENTS, ScopeError, step_scope
from .static import STATIC_MODELS


@dataclass
class _Compilation:
    definition: PipelineDefinition
    nodes: dict[str, PipelineNode]
    components: dict[str, PipelineComponent]
    issues: list[PipelineIssue] = field(default_factory=list)
    incoming: dict[str, list[PipelineEdge]] = field(
        default_factory=lambda: defaultdict(list)
    )
    outgoing: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    order: list[str] = field(default_factory=list)
    features: dict[str, Columns] = field(default_factory=dict)
    unresolved: set[str] = field(default_factory=set)

    def calibration(self, identifier: str) -> bool:
        node = self.nodes.get(identifier)
        return node is not None and node.kind == "calibration"

    def error(
        self,
        code: str,
        message: str,
        node_id: str | None = None,
        *,
        blocks_features: bool = True,
        parameter_path: list[str | int] | None = None,
        fix: tuple[int, int, str] | None = None,
    ) -> None:
        self.issues.append(
            PipelineIssue(
                code=code,
                message=message,
                node_id=node_id,
                parameter_path=parameter_path,
                fix=None
                if fix is None
                else IssueFix(start=fix[0], end=fix[1], text=fix[2]),
            )
        )
        if node_id is not None and blocks_features:
            self.unresolved.add(node_id)

    def warning(
        self,
        code: str,
        message: str,
        node_id: str | None = None,
        *,
        parameter_path: list[str | int] | None = None,
    ) -> None:
        """Report something to review that does not stop the design from running."""
        self.issues.append(
            PipelineIssue(
                code=code,
                message=message,
                node_id=node_id,
                parameter_path=parameter_path,
                severity="warning",
            )
        )

    @property
    def valid(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)


def _validate_identity(compilation: _Compilation) -> None:
    definition = compilation.definition
    if len(compilation.nodes) != len(definition.nodes):
        compilation.error("duplicate_node", "Node IDs must be unique")
        seen = set()
        for node in definition.nodes:
            if node.id in seen:
                compilation.unresolved.add(node.id)
            seen.add(node.id)
    slots = [slot.id for slot in definition.input_slots]
    if not slots or len(slots) != len(set(slots)):
        compilation.error(
            "input_slots", "Declare distinct input slots before publishing"
        )
        compilation.unresolved.update(
            node.id for node in definition.nodes if node.kind == "source"
        )
    fixed = _validate_fixed_threshold(compilation)
    for kind in ("source", "calibration", "policy", "output"):
        if kind == "calibration" and fixed:
            continue
        if sum(node.kind == kind for node in definition.nodes) != 1:
            compilation.error(
                "node_count", f"An executable design requires exactly one {kind} node"
            )
    detectors = _detector_count(definition)
    if detectors == 0:
        compilation.error(
            "node_count", "An executable design requires at least one detector node"
        )
    elif detectors > MAX_DETECTORS:
        compilation.error(
            "node_count",
            f"A design can combine at most {MAX_DETECTORS} detectors; "
            f"this one has {detectors}.",
        )


def _validate_fixed_threshold(compilation: _Compilation) -> bool:
    """The fixed threshold takes one detector's scores, with no calibration step.

    Whether the design has one, so the calibration step is not asked for.
    """
    nodes = compilation.definition.nodes
    if not any(node.component == FIXED_THRESHOLD for node in nodes):
        return False
    if any(node.kind == "calibration" for node in nodes):
        compilation.error(
            "node_count",
            "The fixed threshold takes the detector's scores directly. Remove the "
            "calibration step, or use the calibrated score threshold.",
        )
    if _detector_count(compilation.definition) > 1:
        compilation.error(
            "node_count",
            "The fixed threshold takes one detector. Combine several conditions "
            "in one formula before a rule, or calibrate the detectors together.",
        )
    return True


def _detector_count(definition: PipelineDefinition) -> int:
    return sum(node.kind == "detector" for node in definition.nodes)


# What to write where a step's text is missing or empty.
_EMPTY_TEXT = {
    "expression": "Write a formula, such as dc_voltage * dc_current.",
    "condition": "Write a condition, such as dc_current > 1.",
    "update_when": "Write a condition, such as dc_current > 1.",
    "reset_when": "Write a condition, or leave it empty to never start over.",
    "formulas": "Write a line such as power = dc_voltage * dc_current.",
    "against": "Choose the feature to compare with.",
}
# The characters a name may hold, in words rather than as a pattern.
_NAME_CHARACTERS = {
    "suffix": "Use letters, digits and underscores.",
    "name": "Use letters, digits and underscores, and start with a letter or "
    "an underscore.",
}


def _parameter_message(issue) -> str:
    """A validator's own sentence, without Pydantic's prefix."""
    field = issue["loc"][-1] if issue["loc"] else None
    if issue["type"] in {"missing", "string_too_short"} and field in _EMPTY_TEXT:
        return _EMPTY_TEXT[field]
    if issue["type"] == "string_pattern_mismatch" and field in _NAME_CHARACTERS:
        return _NAME_CHARACTERS[field]
    if issue["type"] == "missing":
        return "Enter a value."
    return issue["msg"].removeprefix("Value error, ")


def _validate_components(compilation: _Compilation) -> None:
    for node in compilation.definition.nodes:
        component = compilation.components.get(node.component)
        if component is None or component.kind != node.kind:
            compilation.error(
                "component", "Unknown component or incompatible node kind", node.id
            )
            continue
        if node.contract_version != component.contract_version:
            compilation.error(
                "component_version",
                "Component contract version is unsupported by this deployment",
                node.id,
            )
            continue
        try:
            node.params = normalized_parameters(node, compilation.definition)
        except ValidationError as exc:
            for issue in exc.errors(include_url=False, include_context=False):
                compilation.error(
                    "parameters",
                    _parameter_message(issue),
                    node.id,
                    parameter_path=parameter_path(issue["loc"], component.fields),
                )
        except (ValueError, TypeError) as exc:
            compilation.error("parameters", str(exc), node.id)


def _index_connections(compilation: _Compilation) -> None:
    seen: set[tuple[str, str]] = set()
    for edge in compilation.definition.edges:
        if edge.source not in compilation.nodes or edge.target not in compilation.nodes:
            compilation.error(
                "connection", "Connection references a missing node", edge.target
            )
            continue
        key = (edge.source, edge.target)
        if key in seen:
            compilation.error(
                "connection", "Duplicate connections are not permitted", edge.target
            )
        seen.add(key)
        compilation.incoming[edge.target].append(edge)
        compilation.outgoing[edge.source].append(edge.target)
    for edge in compilation.definition.edges:
        if edge.source in compilation.nodes and edge.target in compilation.nodes:
            _check_ports(compilation, edge)


def _port(compilation: _Compilation, identifier: str, side: str) -> str | None:
    node = compilation.nodes[identifier]
    component = compilation.components.get(node.component)
    if component is None:
        return None
    return component.output_type if side == "output" else component.input_type


def _check_ports(compilation: _Compilation, edge: PipelineEdge) -> None:
    target = edge.target
    source_type = _port(compilation, edge.source, "output")
    target_type = _port(compilation, target, "input")
    if source_type is None or target_type is None or source_type == target_type:
        return
    if compilation.calibration(target) and source_type == "forecasts":
        return
    compilation.error(
        "port_type", f"Cannot connect {source_type} to {target_type}", target
    )


def _validate_node_connections(compilation: _Compilation, node: PipelineNode) -> None:
    edges = compilation.incoming[node.id]
    detectors = _detector_count(compilation.definition)
    # A calibration step takes one connection from each detector.
    required = {"source": 0, "merge": 2, "calibration": max(detectors, 1)}.get(
        node.kind, 1
    )
    name = node.kind
    if len(edges) < required or (node.kind != "merge" and len(edges) != required):
        expected = "at least two" if node.kind == "merge" else str(required)
        compilation.error(
            "input_count",
            f"{name} requires one incoming connection from each of the {required} "
            "detectors"
            if node.kind == "calibration" and required > 1
            else f"{name} requires {expected} incoming connection(s)",
            node.id,
        )
    if node.kind == "merge" and len({edge.order for edge in edges}) != len(edges):
        compilation.error(
            "merge_order", "Merge connection order values must be distinct", node.id
        )
    if node.kind != "output" and not compilation.outgoing[node.id]:
        compilation.error(
            "disconnected",
            "Every node must reach the evidence output",
            node.id,
            blocks_features=False,
        )
    if node.kind == "output" and compilation.outgoing[node.id]:
        compilation.error(
            "output", "Evidence output cannot connect to another node", node.id
        )


def _topological_order(compilation: _Compilation) -> None:
    pending = {
        identifier: len(compilation.incoming[identifier])
        for identifier in compilation.nodes
    }
    compilation.order = sorted(
        identifier for identifier, count in pending.items() if count == 0
    )
    cursor = 0
    while cursor < len(compilation.order):
        for target in sorted(compilation.outgoing[compilation.order[cursor]]):
            pending[target] -= 1
            if pending[target] == 0:
                compilation.order.append(target)
        cursor += 1
    if len(compilation.order) != len(compilation.nodes):
        compilation.error("cycle", "Pipeline connections must form an acyclic graph")


def _propagate_features(compilation: _Compilation) -> None:
    for identifier in compilation.order:
        edges = sorted(compilation.incoming[identifier], key=lambda item: item.order)
        if identifier in compilation.unresolved or any(
            edge.source not in compilation.features for edge in edges
        ):
            continue
        node = compilation.nodes[identifier]
        branches = [(edge.source, compilation.features[edge.source]) for edge in edges]
        try:
            compilation.features[identifier] = node_features(
                compilation.definition, node, branches
            )
        except ScopeError as exc:
            compilation.error(
                "scope", str(exc), identifier, parameter_path=exc.parameter_path
            )
        except FormulaError as exc:
            compilation.error(
                "formula",
                str(exc),
                identifier,
                parameter_path=[exc.parameter] if exc.parameter else None,
                fix=exc.fix if exc.parameter else None,
            )
        except (ValueError, KeyError) as exc:
            compilation.error("feature_schema", str(exc), identifier)


def _label(compilation: _Compilation, identifier: str) -> str:
    node = compilation.nodes[identifier]
    component = compilation.components.get(node.component)
    return node.label or (component.label if component else node.component)


def _validate_stages(compilation: _Compilation) -> None:
    """Prepare steps run before anything learns, so none may follow a learned step."""
    learned: dict[str, str | None] = {}
    for identifier in compilation.order:
        node = compilation.nodes[identifier]
        edges = sorted(compilation.incoming[identifier], key=lambda item: item.order)
        upstream = next(
            (learned[edge.source] for edge in edges if learned.get(edge.source)), None
        )
        if node.component in PREPARE_COMPONENTS and upstream is not None:
            compilation.error(
                "stage",
                f"{_label(compilation, identifier)} must come before "
                f"{_label(compilation, upstream)}: prepare steps run before "
                "anything learns.",
                identifier,
                blocks_features=False,
            )
        learned[identifier] = (
            identifier if node.component in LEARNED_COMPONENTS else upstream
        )


def _validate_windows(compilation: _Compilation) -> None:
    """Bound the past values all Prepare windows keep, across their features."""
    total = 0
    for identifier, node in compilation.nodes.items():
        edges = compilation.incoming[identifier]
        if (
            node.component not in LANE_COMPONENTS
            or identifier not in compilation.features
            or len(edges) != 1
        ):
            continue
        names = [
            item.name
            for item in compilation.features[edges[0].source]
            if item.value_type == "number"
        ]
        # The features the step uses: a Rolling relation leaves out the one it
        # compares the others with.
        used = step_scope(node.component, node.params, names).selected
        total += kernel(node.component, node.params).held * len(used)
    if total > MAX_WINDOW_VALUES:
        compilation.error(
            "prepare_budget",
            f"Windows hold {total:,} values; the limit is {MAX_WINDOW_VALUES:,}.",
        )


# Features one Lags step may add before it is worth a word: distance and tree
# detectors weigh every feature alike, so many lags drown the current values.
WIDE_LAGS = 24


def _upstream(compilation: _Compilation, identifier: str) -> set[str]:
    """The nodes whose output reaches a node, along any path."""
    seen: set[str] = set()
    pending = [edge.source for edge in compilation.incoming[identifier]]
    while pending:
        key = pending.pop()
        if key not in seen:
            seen.add(key)
            pending.extend(edge.source for edge in compilation.incoming[key])
    return seen


def _validate_width(
    compilation: _Compilation, identifier: str, label: str, added: int
) -> None:
    if added > WIDE_LAGS:
        compilation.warning(
            "wide_lags",
            f"{label} adds {added} features. Detectors that weigh every feature "
            "alike then see mostly the past; keep the lags that carry "
            "information, such as those a reading's profile suggests.",
            identifier,
            parameter_path=["lags"],
        )


def _validate_lags(compilation: _Compilation) -> None:
    """Lags count observations, which is a fixed time back only on a steady stream."""
    source = next(
        (node for node in compilation.nodes.values() if node.kind == "source"), None
    )
    held = {
        item["input"]
        for item in (source.params.get("hold") or [] if source is not None else [])
        if isinstance(item, dict) and "input" in item
    }
    for identifier in compilation.order:
        node = compilation.nodes[identifier]
        edges = compilation.incoming[identifier]
        if (
            node.component != "prepare.lags"
            or identifier not in compilation.features
            or len(edges) != 1
        ):
            continue
        label = _label(compilation, identifier)
        columns = compilation.features[edges[0].source]
        scope = step_scope(
            node.component,
            node.params,
            [item.name for item in columns if item.value_type == "number"],
        )
        _validate_width(compilation, identifier, label, len(scope.added))
        if node.params.get("unit") != "observations":
            # Lags in time look back in time, whatever arrives between.
            continue
        gates = [
            key
            for key in _upstream(compilation, identifier)
            if compilation.nodes[key].component == "prepare.gate"
        ]
        if gates:
            compilation.warning(
                "lags_after_gate",
                f"{label} follows {_label(compilation, gates[0])}, so a lag counts "
                "only the observations it lets through, not a fixed time back. "
                "Count the lags in time, or put them before the Gate.",
                identifier,
            )
        position = {item.name: item for item in columns}
        changing = [
            name
            for name in scope.selected
            if position[name].raw and set(position[name].slots) & held
        ]
        if changing:
            compilation.warning(
                "lags_of_held_input",
                f"{changing[0]} is held between the changes it is sent on, so its "
                "lags in observations repeat one value until it changes and are no "
                "fixed time back. Count the lags in time.",
                identifier,
                parameter_path=["apply_to"],
            )


# Steps whose output carries a feature's past or the time of day.
TEMPORAL_STEPS = frozenset(
    {
        "prepare.lags",
        "prepare.change",
        "prepare.cusum",
        "prepare.deseason",
        "prepare.rolling",
        "prepare.accumulate",
        "prepare.time",
    }
)


def _validate_point_detectors(compilation: _Compilation) -> None:
    """A detector that scores observations alone sees no time unless a step adds it."""
    for identifier in compilation.order:
        node = compilation.nodes[identifier]
        if node.kind != "detector" or not node.component.startswith("detector:"):
            continue
        model = node.component.removeprefix("detector:")
        if MODEL_IDS.get(model) not in POINT_DETECTORS and model not in STATIC_MODELS:
            continue
        shingle = node.params.get("shingle_size")
        if isinstance(shingle, int) and shingle > 1:
            continue
        if any(
            compilation.nodes[key].component in TEMPORAL_STEPS
            for key in _ancestors(compilation, identifier)
        ):
            continue
        compilation.warning(
            "point_detector_without_time",
            f"{_label(compilation, identifier)} scores each observation on its "
            "own, and no step before it carries time. On a reading that follows "
            "its own past, such as a level that wanders or a daily cycle, it then "
            "scores where the level is, not what is unusual. Add Lags or Change "
            "before it, as the reading's profile suggests, or use a detector "
            "that reads the past: matrix profile, DAMP or a forecaster.",
            identifier,
        )


def _feature_labels(compilation: _Compilation, columns: Columns) -> dict[str, str]:
    """Readings by their label, so a message says DC current, not dc_current."""
    slots = {
        slot.id: slot.label for slot in compilation.definition.input_slots if slot.label
    }
    return {
        item.name: slots[item.name]
        for item in columns
        if item.raw and item.slots == [item.name] and item.name in slots
    }


def _validate_values(compilation: _Compilation) -> None:
    """Values a Prepare step will skip: a warning for some, an error for all."""
    for identifier in compilation.order:
        node = compilation.nodes[identifier]
        edges = compilation.incoming[identifier]
        if (
            node.component not in VALUE_CHECKED
            or identifier not in compilation.features
            or len(edges) != 1
        ):
            continue
        columns = compilation.features[edges[0].source]
        labels = _feature_labels(compilation, columns)
        for issue in value_issues(node.component, node.params, columns, labels):
            report = (
                compilation.error if issue.severity == "error" else compilation.warning
            )
            report(
                "values",
                issue.message,
                identifier,
                parameter_path=[issue.parameter],
            )


def _validate_constants(compilation: _Compilation) -> None:
    """A feature that never changes gives a step that learns nothing to learn."""
    for identifier in compilation.order:
        node = compilation.nodes[identifier]
        edges = compilation.incoming[identifier]
        learned = node.component in LEARNED_COMPONENTS
        if (
            not (learned or node.kind == "detector")
            or identifier not in compilation.features
            or len(edges) != 1
        ):
            continue
        columns = compilation.features[edges[0].source]
        names = [item.name for item in columns if item.value_type == "number"]
        used = set(
            step_scope(node.component, node.params, names).selected
            if learned
            else names
        )
        for item in columns:
            if (
                item.name in used
                and item.minimum is not None
                and item.minimum == item.maximum
            ):
                label = _label(compilation, identifier)
                compilation.warning(
                    "constant_feature",
                    f"{item.name} is always {item.minimum:g}, so {label} gives "
                    "every observation the same score."
                    if node.component == RULE_DETECTOR
                    else f"{item.name} is always {item.minimum:g}, so "
                    f"{label} learns nothing from it. "
                    "Use it in a formula or condition, then leave it out with "
                    "Select features.",
                    identifier,
                )


def _online(compilation: _Compilation, node: PipelineNode) -> bool:
    """Whether a detector runs on the stream: it learns there, is pretrained
    or follows a rule."""
    return streams(node.component)


def _validate_model(compilation: _Compilation) -> None:
    for detector in compilation.definition.nodes:
        if (
            detector.kind != "detector"
            or detector.id not in compilation.features
            or not _online(compilation, detector)
        ):
            continue
        errors = adaptive_input_errors(detector, compilation.features[detector.id])
        for code, message in errors:
            compilation.error(code, message, detector.id)
        _validate_warmup(compilation, detector)


def _validate_warmup(compilation: _Compilation, detector: PipelineNode) -> None:
    """A detector that keeps a sample before it scores needs a training window
    at least as long, or the run stops at its start."""
    needed = detector_warmup(
        detector.component.removeprefix("detector:"), detector.params
    )
    window = compilation.definition.settings.training_window_size
    if needed > window:
        compilation.error(
            "training_window",
            f"{_label(compilation, detector.id)} needs a warm-up of at least "
            f"{needed:,} updates before it scores, but the training window has "
            f"{window:,}. Raise the training window to at least {needed:,}, or "
            "make the detector's sample smaller.",
            detector.id,
            blocks_features=False,
        )


def _fits_once(compilation: _Compilation) -> bool:
    """Whether some step is fitted once on the training window."""
    return any(
        component_learning(node.component) == "batch"
        for node in compilation.definition.nodes
    )


def _ancestors(compilation: _Compilation, identifier: str) -> list[str]:
    seen: dict[str, None] = {}
    pending = [edge.source for edge in compilation.incoming[identifier]]
    while pending:
        current = pending.pop()
        if current not in seen and current in compilation.nodes:
            seen[current] = None
            pending.extend(edge.source for edge in compilation.incoming[current])
    return list(seen)


def _learned(compilation: _Compilation) -> dict[str, str]:
    """How each learned step learns, by node.

    A rule detector is listed as "rule": it learns nothing, and what may feed
    it and which policy fits it follow from that.
    """
    modes = {}
    for identifier, node in compilation.nodes.items():
        mode = (
            "rule"
            if node.component == RULE_DETECTOR
            else component_learning(node.component)
        )
        if mode != "none":
            modes[identifier] = mode
    return modes


def _validate_branches(compilation: _Compilation, modes: dict[str, str]) -> None:
    """A detector reads only steps that learn as it does.

    A pretrained detector has learned already, and a rule detector learns
    nothing, so neither reads a step that learns.
    """
    for identifier, node in compilation.nodes.items():
        if node.kind != "detector" or identifier not in modes:
            continue
        for upstream in _ancestors(compilation, identifier):
            other = modes.get(upstream)
            if other is None or other == modes[identifier]:
                continue
            reason = (
                "the detector is pretrained and reads only steps that do not learn."
                if modes[identifier] == "pretrained"
                else "the detector follows a rule and reads only steps that do not "
                "learn."
                if modes[identifier] == "rule"
                else "it learns continuously, and the detector is fitted once."
                if other == "online"
                else "it is fitted once, and the detector learns continuously."
            )
            compilation.error(
                "learning",
                f"{_label(compilation, upstream)} can't feed "
                f"{_label(compilation, identifier)}: {reason}",
                upstream,
                blocks_features=False,
            )


# Why a policy cannot follow a calibration step that keeps adapting.
_NEEDS_FIXED_SPLIT = {
    "policy.martingale": "The conformal alarm policy needs the fixed split, whose "
    "p-values are exact.",
    "policy.quantile": "The calibrated score threshold takes its quantile from a "
    "fixed split.",
}


def _validate_calibration(compilation: _Compilation) -> bool:
    """A policy fits its calibration step: the fixed split gives p-values and a
    frozen threshold, an adapting method gives a boundary to exceed."""
    calibration = next(
        (node for node in compilation.definition.nodes if node.kind == "calibration"),
        None,
    )
    policy = next(
        (node for node in compilation.definition.nodes if node.kind == "policy"), None
    )
    if calibration is None or policy is None:
        return True
    method = calibrator_id(calibration.component)
    label = _label(compilation, calibration.id)
    if method is None:
        if policy.component == EXCEEDANCE_RULE:
            compilation.error(
                "calibration",
                f"The exceedance rule needs a calibration step that sets an alarm "
                f"rate, such as {CALIBRATORS['split']['name']} or "
                f"{CALIBRATORS['aci']['name']}. With {label}, use the calibrated "
                "score threshold.",
                policy.id,
            )
            return False
        return True
    if policy.component in _NEEDS_FIXED_SPLIT:
        compilation.error(
            "calibration",
            f"{_NEEDS_FIXED_SPLIT[policy.component]} With {label}, use the "
            "exceedance rule.",
            policy.id,
        )
        return False
    _size_automatic_window(compilation, calibration, policy, method)
    _validate_calibration_window(compilation, calibration, policy, method)
    _validate_blindness(compilation, calibration)
    _validate_step_size(compilation, calibration)
    return True


def _validate_blindness(compilation: _Compilation, calibration: PipelineNode) -> None:
    """Where an adapting boundary learns a rule's condition as the norm.

    A rule that scores a condition's 0/1 flag makes a condition that holds for
    a while what the boundary expects.
    """
    flags = [
        identifier
        for identifier in _ancestors(compilation, calibration.id)
        if compilation.nodes[identifier].component == RULE_DETECTOR
        and any(
            compilation.nodes[step].component == "prepare.condition"
            for step in _ancestors(compilation, identifier)
        )
    ]
    if flags:
        compilation.warning(
            "blind",
            f"{_label(compilation, calibration.id)} keeps adapting, so a rule's "
            "condition that holds for a while becomes what it expects, and the "
            "monitor goes quiet while the condition lasts. For a rule, use the "
            "fixed split with the calibrated score threshold at 1.0.",
            calibration.id,
        )


def _boundary_terms(
    compilation: _Compilation, calibration: PipelineNode, policy: PipelineNode
) -> tuple[float, int, str, int] | None:
    """The alarm rate, detectors, fusion and exceedances in a row that size a
    calibration window; none while the alarm rate is out of range, which is
    reported with the step's other settings."""
    alpha = calibration.params.get("alpha")
    if not isinstance(alpha, float) or not 0 < alpha < 1:
        return None
    consecutive = policy.params.get("consecutive", 1)
    return (
        alpha,
        _detector_count(compilation.definition),
        fusion_mode(calibration.params),
        consecutive if isinstance(consecutive, int) and consecutive > 0 else 1,
    )


def _size_automatic_window(
    compilation: _Compilation,
    calibration: PipelineNode,
    policy: PipelineNode,
    method: str,
) -> None:
    """An automatic calibration window takes its size from the alarm rate."""
    settings = compilation.definition.settings
    terms = _boundary_terms(compilation, calibration, policy)
    if settings.calibration_window_automatic and terms is not None:
        settings.calibration_window_size = automatic_window(method, *terms)


def _validate_calibration_window(
    compilation: _Compilation,
    calibration: PipelineNode,
    policy: PipelineNode,
    method: str,
) -> None:
    """A boundary at a small alarm rate needs enough calibration scores.

    With too few, the boundary is the largest score of its window, so one
    spike lifts it until the window lets the spike go and the monitor misses
    anything smaller meanwhile. An alarm that takes several scores in a row
    above the boundary needs as many above it in the window, or the boundary
    follows a lasting change before the alarm fires. A monitor must not go
    blind like that, so the design does not run.
    """
    terms = _boundary_terms(compilation, calibration, policy)
    if terms is None:
        return
    alpha, detectors, fusion, consecutive = terms
    window = compilation.definition.settings.calibration_window_size
    needed = minimum_window(method, alpha, detectors, fusion, consecutive)
    if window >= needed:
        return
    base = minimum_window(method, alpha, detectors, fusion)
    reasons = []
    if window < base:
        reasons.append(
            "With fewer, the boundary is the largest score of the window: one "
            "spike lifts it until the window lets the spike go, and the monitor "
            "misses anything smaller meanwhile."
        )
    if detectors > 1 and fusion == "max" and window < base:
        reasons.append(
            f"{detectors} detectors combined by max each reach the top rank, so "
            f"they need {detectors} times the observations one detector would."
        )
    if needed > base:
        reasons.append(
            f"An alarm takes {consecutive:,} scores in a row above the boundary, "
            "and the window has to let as many lie above it, or the boundary "
            "follows a lasting change before the alarm fires."
        )
    compilation.error(
        "calibration_window",
        f"One score in {_one_in(alpha)} above the boundary needs at least "
        f"{needed:,} calibration observations; {window:,} are set. "
        + " ".join(reasons)
        + " Lengthen calibration, or allow more scores above the boundary.",
        calibration.id,
        blocks_features=False,
    )


def _one_in(alpha: float) -> str:
    return f"{max(round(1 / alpha), 2):,}"


def _validate_step_size(compilation: _Compilation, calibration: PipelineNode) -> None:
    """ACI's step size against its alarm rate.

    Each score above the boundary lowers the rate ACI aims at by about the step size,
    and each one below raises it by step size x alarm rate. A step larger than
    the room between the alarm rate and the smallest rate the window can tell
    apart sends the aim below it after a single exceedance, so the boundary
    stays at the largest score seen until about 1 / alarm rate scores later.
    """
    method = calibrator_id(calibration.component)
    if method not in {"aci", "bocpd_aci"}:
        return
    alpha = calibration.params.get("alpha")
    gamma = calibration.params.get("gamma")
    if not isinstance(alpha, float) or not isinstance(gamma, float):
        return
    window = compilation.definition.settings.calibration_window_size
    # ACI takes its boundary from the window, the Bayesian one from its model,
    # which reaches any rate above 0.
    room = alpha - 2 / (window + 1) if method == "aci" else alpha
    if gamma * (1 - alpha) <= room:
        return
    advice = (
        f"Use a step size below {Decimal(repr(float(f'{room:.2g}'))):f}"
        if room > 0
        else "Lengthen calibration, then lower the step size"
    )
    compilation.warning(
        "step_size",
        f"After each score above the boundary, a step size of "
        f"{Decimal(repr(gamma)):f} makes the boundary the largest score seen, "
        f"and it stays there for up to about {_one_in(alpha)} observations: "
        "the monitor raises one alarm and then misses smaller ones. "
        f"{advice}.",
        calibration.id,
        parameter_path=["gamma"],
    )


_RULE_CALIBRATION = 60


def _validate_rule_calibration(compilation: _Compilation) -> None:
    """A design of rules alone learns nothing, so its calibration window is
    all it waits for, and what it sees there sets the threshold."""
    detectors = [
        node for node in compilation.definition.nodes if node.kind == "detector"
    ]
    if not detectors or any(node.component != RULE_DETECTOR for node in detectors):
        return
    if any(node.component == FIXED_THRESHOLD for node in compilation.definition.nodes):
        return
    window = compilation.definition.settings.calibration_window_size
    if window <= _RULE_CALIBRATION:
        return
    compilation.warning(
        "rule_calibration",
        f"A rule learns nothing, yet it scores only after the calibration window "
        f"of {window:,} observations, and a rule that holds there raises the "
        "threshold to its own score, so it cannot alarm above it later. A short "
        f"window, such as {_RULE_CALIBRATION // 2}, starts it sooner.",
        detectors[0].id,
    )


def _validate_fixed_learning(compilation: _Compilation, modes: dict) -> None:
    """The fixed threshold scores what arrives, so its detector takes it in."""
    for identifier, node in compilation.nodes.items():
        if node.component != FIXED_THRESHOLD:
            continue
        if "batch" in {modes.get(item) for item in _ancestors(compilation, identifier)}:
            compilation.error(
                "calibration",
                "The fixed threshold needs a detector that takes in every "
                "observation. A detector fitted once alarms through a "
                "calibration step.",
                identifier,
            )


def _validate_learning(compilation: _Compilation) -> None:
    """What may be combined follows from how each step learns."""
    _validate_rule_calibration(compilation)
    modes = _learned(compilation)
    _validate_branches(compilation, modes)
    _validate_fixed_learning(compilation, modes)
    if not _validate_calibration(compilation):
        return
    for identifier, node in compilation.nodes.items():
        if node.kind != "policy":
            continue
        upstream = {modes.get(item) for item in _ancestors(compilation, identifier)}
        if node.component == "policy.quantile":
            if not upstream & {"online", "pretrained", "rule"} and "batch" in upstream:
                compilation.error(
                    "calibration",
                    "The calibrated score threshold needs a detector that takes in "
                    "every observation. With detectors fitted once, use the "
                    "conformal alarm policy.",
                    identifier,
                )
            continue
        if node.component != "policy.martingale":
            continue
        if "online" in upstream:
            compilation.error(
                "calibration",
                "The conformal alarm policy needs detectors that stop learning "
                "before calibration. Use the calibrated score threshold.",
                identifier,
            )
        elif "pretrained" in upstream:
            compilation.error(
                "calibration",
                "The conformal alarm policy does not run on a pretrained "
                "forecaster. Use the calibrated score threshold.",
                identifier,
            )
        elif "rule" in upstream:
            compilation.error(
                "calibration",
                "The conformal alarm policy does not run on a rule detector. Use "
                "the calibrated score threshold.",
                identifier,
            )


def _definition_fingerprint(definition: PipelineDefinition) -> str:
    executable = definition.model_dump(mode="json")
    # The compiled window is what runs; how it was chosen changes nothing.
    executable["settings"].pop("calibration_window_automatic", None)
    for slot in executable["input_slots"]:
        slot.pop("label", None)
    for node in executable["nodes"]:
        node.pop("label", None)
    executable["nodes"] = sorted(executable["nodes"], key=lambda item: item["id"])
    executable["edges"] = sorted(
        executable["edges"],
        key=lambda item: (item["target"], item["order"], item["source"]),
    )
    return digest(executable)


def validate_pipeline(definition: PipelineDefinition) -> PipelineValidation:
    """Normalize known parameters and collect errors for incomplete drafts."""
    normalized = definition.model_copy(deep=True)
    compilation = _Compilation(
        normalized,
        {node.id: node for node in normalized.nodes},
        {item.id: item for item in pipeline_components()},
    )
    _validate_identity(compilation)
    _validate_components(compilation)
    _index_connections(compilation)
    for node in normalized.nodes:
        _validate_node_connections(compilation, node)
    _topological_order(compilation)
    _propagate_features(compilation)
    _validate_stages(compilation)
    _validate_windows(compilation)
    _validate_lags(compilation)
    _validate_point_detectors(compilation)
    _validate_values(compilation)
    _validate_constants(compilation)
    _validate_model(compilation)
    _validate_learning(compilation)
    if not fits_json_budget(normalized, MAX_PIPELINE_EXECUTION_BYTES):
        compilation.error(
            "configuration_budget",
            "Normalized definition exceeds the 96KiB execution configuration budget",
        )
    if _fits_once(compilation) and normalized.settings.training_window_size < 20:
        compilation.error(
            "training", "Static baseline requires at least 20 training observations"
        )
    return PipelineValidation(
        valid=compilation.valid,
        issues=compilation.issues,
        definition=normalized,
        order=compilation.order,
        features=compilation.features,
        fingerprint=_definition_fingerprint(normalized) if compilation.valid else None,
    )


def compile_pipeline(definition: PipelineDefinition) -> PipelineValidation:
    result = validate_pipeline(definition)
    if not result.valid:
        raise ValueError(
            "; ".join(
                item.message for item in result.issues if item.severity == "error"
            )
        )
    return result
