"""Wave B2 pipeline tests: discrete literals, typing, scoping, and compilation."""

from itertools import pairwise

import pytest
from off_key_core.models.pipeline_formula import evaluator, parse
from off_key_core.models.pipelines import compile_pipeline, validate_pipeline
from off_key_core.schemas.pipelines import (
    BoundInput,
    InputSlot,
    PipelineDefinition,
    PipelineEdge,
    PipelineNode,
    PipelineSettings,
)


def test_formula_parses_and_evaluates_string_and_boolean_literals():
    types = {"power": "number", "mode": "text", "enabled": "boolean"}

    expr = evaluator(
        parse(
            'mode == "running" and enabled and power > 10', condition=True, types=types
        )
    )
    assert expr({"power": 15.0, "mode": "running", "enabled": True}) is True
    assert expr({"power": 15.0, "mode": "idle", "enabled": True}) is False
    assert expr({"power": 15.0, "mode": "running", "enabled": False}) is False

    negated = evaluator(
        parse("not enabled or mode != 'fault'", condition=True, types=types)
    )
    assert negated({"power": 0.0, "mode": "fault", "enabled": True}) is False
    assert negated({"power": 0.0, "mode": "fault", "enabled": False}) is True
    assert negated({"power": 0.0, "mode": "ok", "enabled": True}) is True

    # Strict equality: boolean True does NOT equal numeric 1.0, and string escapes work
    escaped = evaluator(
        parse(r'mode == "a\"b\\c" and enabled == true', condition=True, types=types)
    )
    assert escaped({"power": 0.0, "mode": 'a"b\\c', "enabled": True}) is True

    conditional = evaluator(parse('if(mode == "running", power * 2, 0)', types=types))
    assert conditional({"power": 7.5, "mode": "running", "enabled": True}) == 15.0
    assert conditional({"power": 7.5, "mode": "idle", "enabled": True}) == 0.0


@pytest.mark.parametrize(
    "formula",
    [
        "mode + 1",
        "enabled * 2",
        'mode > "a"',
        "mode == 1",
        'enabled == "true"',
        "enabled == 1",
        "abs(mode)",
        'if(enabled, mode, "idle")',
    ],
)
def test_formula_rejects_invalid_discrete_operations(formula):
    types = {"power": "number", "mode": "text", "enabled": "boolean"}
    with pytest.raises(ValueError):
        parse(formula, condition=True, types=types)


def _mixed_pipeline(
    *,
    slots: list[InputSlot] | None = None,
    extra_nodes: list[PipelineNode] | None = None,
    edges: list[PipelineEdge] | None = None,
) -> PipelineDefinition:
    input_slots = slots or [
        InputSlot(id="power", label="Power", value_type="number"),
        InputSlot(id="mode", label="Mode", value_type="text"),
        InputSlot(id="enabled", label="Enabled", value_type="boolean"),
    ]
    nodes = [
        PipelineNode(id="input", kind="source", component="source.aligned"),
        *(extra_nodes or []),
        PipelineNode(
            id="model",
            kind="detector",
            component="detector:pyod_iforest",
            params={"n_estimators": 10, "contamination": 0.1, "random_state": 42},
        ),
        PipelineNode(
            id="calibrate",
            kind="calibration",
            component="calibrate.fixed_split",
        ),
        PipelineNode(
            id="policy",
            kind="policy",
            component="policy.martingale",
            params={
                "trackers": [
                    {
                        "tracker_id": "primary",
                        "alarm_statistic": "restarted_martingale",
                        "threshold_config": {"mode": "manual", "value": 100.0},
                        "betting_function": "power",
                        "epsilon": 0.5,
                    }
                ]
            },
        ),
        PipelineNode(id="output", kind="output", component="output.evidence"),
    ]
    if edges is None:
        chain = [
            "input",
            *(node.id for node in (extra_nodes or [])),
            "model",
            "calibrate",
            "policy",
            "output",
        ]
        edges = [
            PipelineEdge(source=left, target=right) for left, right in pairwise(chain)
        ]
    return PipelineDefinition(
        input_slots=input_slots,
        nodes=nodes,
        edges=edges,
        settings=PipelineSettings(training_window_size=20, calibration_window_size=5),
    )


def test_compile_mixed_pipeline_auto_scopes_numeric_steps_and_preserves_context():
    definition = _mixed_pipeline(
        extra_nodes=[
            PipelineNode(
                id="gate",
                kind="transform",
                component="prepare.gate",
                params={"condition": 'mode == "running" and enabled'},
            ),
            PipelineNode(
                id="diff",
                kind="transform",
                component="prepare.change",
                params={},
            ),
            PipelineNode(
                id="mute",
                kind="transform",
                component="prepare.mute",
                params={"condition": "not enabled"},
            ),
            PipelineNode(
                id="scale",
                kind="transform",
                component="static.standard_scaler",
                params={},
            ),
        ]
    )
    compiled = compile_pipeline(definition)
    assert compiled.valid, compiled.issues

    # Source carries all three slots with their value_type
    source_types = {f.name: f.value_type for f in compiled.features["input"]}
    assert source_types == {"power": "number", "mode": "text", "enabled": "boolean"}

    # Prepare lane step keeps discrete context columns alongside numeric output
    diff_types = {f.name: f.value_type for f in compiled.features["diff"]}
    assert diff_types == {
        "power": "number",
        "power_diff1": "number",
        "mode": "text",
        "enabled": "boolean",
    }

    # Learned scaler receives only numeric columns
    scale_types = {f.name: f.value_type for f in compiled.features["scale"]}
    assert scale_types == {"power": "number", "power_diff1": "number"}


def test_compile_rejects_explicit_discrete_target_or_zero_numeric_detector():
    # Explicitly targeting a discrete column in a numeric lane step fails
    bad_apply_to = _mixed_pipeline(
        extra_nodes=[
            PipelineNode(
                id="diff",
                kind="transform",
                component="prepare.change",
                params={"apply_to": ["mode"]},
            ),
        ]
    )
    result = validate_pipeline(bad_apply_to)
    assert not result.valid
    assert any("mode" in issue.message for issue in result.issues)

    # Zero numeric features reaching a detector fails
    discrete_only = _mixed_pipeline(
        slots=[
            InputSlot(id="mode", label="Mode", value_type="text"),
            InputSlot(id="enabled", label="Enabled", value_type="boolean"),
        ]
    )
    result_zero = validate_pipeline(discrete_only)
    assert not result_zero.valid
    assert any("numeric" in issue.message.lower() for issue in result_zero.issues)


def test_default_number_value_type_is_omitted_from_serialization():
    slot = InputSlot(id="power", label="Power")
    assert "value_type" not in slot.model_dump(mode="json")

    discrete_slot = InputSlot(id="mode", label="Mode", value_type="text")
    assert discrete_slot.model_dump(mode="json")["value_type"] == "text"

    binding = BoundInput(
        slot_id="power",
        reading_id="r-1",
        entity_id="dev-1",
        accepted_topic="telemetry/dev-1/power",
        input_key="power",
    )
    assert "value_type" not in binding.model_dump(mode="json")
