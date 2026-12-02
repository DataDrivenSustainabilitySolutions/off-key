"""Blocks: chains of steps a design copies in, kept outside any design."""

from collections.abc import Mapping, Sequence
from typing import Any

from ..schemas.pipelines import PipelineBlockStep, PipelineDefinition
from .pipeline_catalog import pipeline_components


def require_block_steps(steps: Sequence[PipelineBlockStep]) -> None:
    """Accept steps that take features and give features, and a detector last.

    A chain connects each step to the next. The input, a merge, the
    calibration step, the detection rule and the output have connections a
    chain cannot keep, so they stay with their design. A detector ends the
    chain, so a block can be a whole scorer that a design calibrates.
    """
    components = {item.id: item for item in pipeline_components()}
    for position, step in enumerate(steps, start=1):
        component = components.get(step.component)
        if component is None or component.contract_version != step.contract_version:
            raise ValueError(f"{step.component} is not a step this version offers")
        last = position == len(steps)
        if component.kind == "detector" and not last:
            raise ValueError(
                f"{component.label} ends a block: a detector gives scores, and "
                "the steps of a block take features."
            )
        if component.kind not in ("transform", "detector"):
            raise ValueError(
                f"{component.label} cannot be part of a block. A block holds "
                "steps between the input and the calibration, a detector last."
            )


def _holds(params: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    return all(params.get(key) == value for key, value in wanted.items())


def ran_steps(
    definition: PipelineDefinition, steps: Sequence[PipelineBlockStep]
) -> bool:
    """Whether a design runs the steps one after another, each with at least
    the settings the block gives it."""
    nodes = {node.id: node for node in definition.nodes}
    following: dict[str, list[str]] = {}
    for edge in definition.edges:
        following.setdefault(edge.source, []).append(edge.target)

    def matches(node_id: str, index: int) -> bool:
        node, step = nodes[node_id], steps[index]
        if node.component != step.component or not _holds(node.params, step.params):
            return False
        if index + 1 == len(steps):
            return True
        return any(matches(target, index + 1) for target in following.get(node_id, ()))

    return any(matches(node_id, 0) for node_id in nodes)
