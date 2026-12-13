"""Runtime view of the shared compiler's canonical execution plan."""

from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from off_key_core.models.pipeline_parameters import fusion_mode
from off_key_core.models.pipeline_prepare import StageSplit, stage_split
from off_key_core.models.pipelines import compile_pipeline, execution_fingerprint
from off_key_core.schemas.pipeline_versions import component_learning
from off_key_core.schemas.pipelines import PipelineExecutionConfig, PipelineValidation

from ..execution_errors import ObservationRejected


@dataclass
class ExecutionPlan:
    execution: PipelineExecutionConfig
    compiled: PipelineValidation = field(init=False)
    _nodes: dict = field(init=False, repr=False)
    _parents: dict = field(init=False, repr=False)
    _names: dict = field(init=False, repr=False)
    _feature_nodes: list = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.compiled = compile_pipeline(self.execution.definition)
        if self.execution.fingerprint != execution_fingerprint(
            self.execution.definition, self.execution.bindings
        ):
            raise ValueError("Bound executable fingerprint differs from its definition")
        self._nodes = {node.id: node for node in self.compiled.definition.nodes}
        self._parents = self.compiled.incoming
        self._names = self.compiled.feature_names
        self._feature_nodes = [
            self._nodes[identifier]
            for identifier in self.compiled.order
            if self._nodes[identifier].kind in {"transform", "merge"}
        ]

    @property
    def nodes(self):
        return self._nodes

    def parents(self, identifier: str) -> list[str]:
        return self._parents[identifier]

    def names(self, identifier: str) -> list[str]:
        return self._names[identifier]

    def feature_types(self, identifier: str) -> dict[str, str]:
        return {
            item.name: item.value_type
            for item in self.compiled.features.get(identifier, [])
        }

    def numeric_names(self, identifier: str) -> list[str]:
        return [
            item.name
            for item in self.compiled.features.get(identifier, [])
            if item.value_type == "number"
        ]

    @cached_property
    def source_id(self) -> str:
        return self.compiled.source_id

    @cached_property
    def detector_id(self) -> str:
        return self.compiled.detector_id

    @cached_property
    def detector_ids(self) -> list[str]:
        """Every detector, in the order the run keeps them; most designs have one."""
        return self.compiled.detector_ids

    @cached_property
    def detector_inputs(self) -> dict[str, str]:
        """The node whose features each detector reads."""
        return self.compiled.detector_inputs

    @property
    def fused(self) -> bool:
        """Several detectors feed the policy, which combines them."""
        return len(self.detector_ids) > 1

    @cached_property
    def fusion(self) -> str:
        """How the calibration step combines detectors: max or mean."""
        identifier = self.compiled.calibration_id or self.policy_id
        return fusion_mode(self.nodes[identifier].params)

    def batch_ids(self) -> list[str]:
        """The detectors fitted once, in the run's order."""
        return [
            identifier
            for identifier in self.detector_ids
            if component_learning(self.nodes[identifier].component) == "batch"
        ]

    def streaming_ids(self) -> list[str]:
        """The detectors that score and then take in every observation: those that
        learn continuously and those that are pretrained."""
        return [
            identifier
            for identifier in self.detector_ids
            if component_learning(self.nodes[identifier].component) != "batch"
        ]

    def detector_features(self, detector_id: str) -> list[str]:
        """The numeric features one detector scores, in their order."""
        return self.numeric_names(self.detector_inputs[detector_id])

    def reads(self, detector_id: str) -> frozenset[str]:
        """The nodes whose features reach a detector, its input included."""
        needed: set[str] = set()
        pending = [self.detector_inputs[detector_id]]
        while pending:
            identifier = pending.pop()
            if identifier not in needed:
                needed.add(identifier)
                pending.extend(self.parents(identifier))
        return frozenset(needed)

    def owned(self, detector_id: str) -> frozenset[str]:
        """The nodes this detector's graph reports, as the first one to read them.

        Adaptive detectors each learn their own copy of a step they share, so
        only the first copy counts in the diagnostics.
        """
        earlier = self.detector_ids[: self.detector_ids.index(detector_id)]
        return self.reads(detector_id).difference(
            *(self.reads(identifier) for identifier in earlier)
        )

    @cached_property
    def policy_id(self) -> str:
        return self.compiled.policy_id

    @cached_property
    def output_id(self) -> str:
        return self.compiled.output_id

    @cached_property
    def feature_output_id(self) -> str:
        return self.compiled.feature_output_id

    @cached_property
    def stage(self) -> StageSplit | None:
        """The Prepare stage, when the design has one."""
        return stage_split(self.compiled)

    @cached_property
    def learned_nodes(self) -> list:
        """Feature nodes after the Prepare stage, in compiled order."""
        if self.stage is None:
            return self._feature_nodes
        steps = set(self.stage.steps)
        return [node for node in self._feature_nodes if node.id not in steps]

    @cached_property
    def input_columns(self) -> list[str]:
        """Learned stage inputs: numeric readings, or prepared numeric features."""
        if self.stage is None:
            return self.numeric_names(self.source_id)
        return self.stage.columns({key: self.numeric_names(key) for key in self._names})

    @cached_property
    def _expected_inputs(self) -> frozenset[str]:
        return frozenset(item.input_key for item in self.execution.bindings)

    @cached_property
    def _slot_inputs(self) -> list[tuple[str, str, str]]:
        by_slot = {item.slot_id: item.input_key for item in self.execution.bindings}
        return [
            (slot.id, by_slot[slot.id], slot.value_type)
            for slot in self.compiled.definition.input_slots
        ]

    def bind(self, data: dict[str, Any]) -> dict[str, float | bool | str]:
        expected = self._expected_inputs
        if set(data) != expected:
            raise ObservationRejected(
                "Pipeline inputs differ from the bound reading schema; "
                f"missing={sorted(expected - data.keys())}, "
                f"extra={sorted(data.keys() - expected)}"
            )
        bound: dict[str, float | bool | str] = {}
        for slot, key, value_type in self._slot_inputs:
            raw = data[key]
            if value_type == "boolean":
                if not isinstance(raw, bool):
                    raise ValueError(f"Slot {slot!r} requires a boolean value")
                bound[slot] = raw
            elif value_type in ("text", "identifier"):
                if not isinstance(raw, str):
                    raise ValueError(f"Slot {slot!r} requires a text value")
                bound[slot] = raw
            else:
                if isinstance(raw, bool):
                    raise ValueError(f"Slot {slot!r} requires a numeric value")
                bound[slot] = float(raw)
        return bound

    @property
    def output_features(self) -> list[str]:
        return self.numeric_names(self.feature_output_id)
