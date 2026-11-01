"""Designs: no lane, a calibration step, and checks by learning mode."""

from itertools import pairwise

import pytest
from off_key_core.models.pipeline_catalog import pipeline_catalog
from off_key_core.models.pipelines import pipeline_components, validate_pipeline
from off_key_core.schemas.pipelines import PipelineDefinition

from tests.support.pipelines import template

SOURCE = {"id": "input", "kind": "source", "component": "source.aligned"}
OUTPUT = {"id": "output", "kind": "output", "component": "output.evidence"}
IFOREST = "detector:pyod_iforest"
MAD = "detector:aberrant_moving_mad"


def design(*detectors, policy="policy.quantile", scaler=None):
    """A schema 2 design: each detector reads the input, all feed one fixed split."""
    nodes = [dict(SOURCE)]
    edges = []
    for index, component in enumerate(detectors, start=1):
        identifier = f"detector_{index}"
        params = {"window_size": 10} if component == MAD else {"n_estimators": 10}
        nodes.append(
            {
                "id": identifier,
                "kind": "detector",
                "component": component,
                "params": params,
            }
        )
        reads = "input"
        if scaler is not None and index == 1:
            nodes.append({"id": "scale", "kind": "transform", "component": scaler})
            edges.append({"source": "input", "target": "scale"})
            reads = "scale"
        edges.append({"source": reads, "target": identifier})
        edges.append({"source": identifier, "target": "calibrate", "order": index - 1})
    nodes += [
        {
            "id": "calibrate",
            "kind": "calibration",
            "component": "calibrate.fixed_split",
        },
        {"id": "policy", "kind": "policy", "component": policy},
        dict(OUTPUT),
    ]
    edges += [
        {"source": "calibrate", "target": "policy"},
        {"source": "policy", "target": "output"},
    ]
    return PipelineDefinition.model_validate(
        {
            "schema_version": 2,
            "input_slots": [{"id": "a", "label": "A"}],
            "nodes": nodes,
            "edges": edges,
            "settings": {"training_window_size": 30, "calibration_window_size": 20},
        }
    )


def issues(definition):
    # Detectors on raw values are said once; these designs test other rules.
    return [
        (item.code, item.node_id)
        for item in validate_pipeline(definition).issues
        if item.code != "point_detector_without_time"
    ]


def test_a_schema_2_design_needs_a_calibration_step():
    data = {
        "schema_version": 2,
        "input_slots": [{"id": "a", "label": "A"}],
        "nodes": [
            SOURCE,
            {
                "id": "detector",
                "kind": "detector",
                "component": MAD,
                "params": {"window_size": 10},
            },
            {"id": "policy", "kind": "policy", "component": "policy.quantile"},
            OUTPUT,
        ],
        "edges": [
            {"source": "input", "target": "detector"},
            {"source": "detector", "target": "policy"},
            {"source": "policy", "target": "output"},
        ],
    }
    found = issues(PipelineDefinition.model_validate(data))

    assert ("node_count", None) in found
    assert ("port_type", "policy") in found


def test_a_detector_reads_steps_that_learn_as_it_does():
    found = issues(
        design(IFOREST, policy="policy.martingale", scaler="adaptive.standard_scaler")
    )

    assert ("learning", "scale") in found
    assert (
        issues(
            design(IFOREST, policy="policy.martingale", scaler="static.standard_scaler")
        )
        == []
    )


def test_detectors_that_learn_differently_meet_at_the_calibration_step():
    assert issues(design(IFOREST, MAD)) == []


def test_the_martingale_needs_detectors_that_stop_learning():
    assert ("calibration", "policy") in issues(design(MAD, policy="policy.martingale"))
    assert issues(design(IFOREST, policy="policy.martingale")) == []


def test_the_score_threshold_needs_a_detector_that_takes_in_every_observation():
    assert issues(design(IFOREST, policy="policy.quantile")) == [
        ("calibration", "policy")
    ]
    assert issues(design(MAD, policy="policy.quantile")) == []
    assert issues(design(IFOREST, MAD, policy="policy.quantile")) == []


def test_every_detector_gives_scores_and_the_calibration_step_p_values():
    components = {item.id: item for item in pipeline_components()}

    # A forecaster step hands its forecast on with the score.
    assert {
        item.output_type
        for item in components.values()
        if item.kind == "detector" and "forecast" not in item.id
    } == {"scores"}
    assert {
        item.output_type
        for item in components.values()
        if item.kind == "detector" and "forecast" in item.id
    } == {"forecasts"}
    # A rule detector learns nothing.
    assert {
        item.learning for item in components.values() if item.kind == "detector"
    } == {"batch", "online", "pretrained", "none"}
    fixed = components["calibrate.fixed_split"]
    assert (fixed.input_type, fixed.output_type) == ("scores", "p_values")
    assert {
        components[identifier].input_type
        for identifier in ("policy.martingale", "policy.quantile")
    } == {"p_values"}


def test_templates_are_schema_2_with_their_calibration_step():
    catalog = pipeline_catalog().model_dump(mode="json")

    assert {item["id"] for item in catalog["components"]} >= {
        "calibrate.fixed_split",
        "calibrate.aci",
        "policy.exceedance",
    }
    for item in catalog["templates"]:
        definition = item["definition"]
        identifiers = [node["id"] for node in definition["nodes"]]
        assert definition["schema_version"] == 2 and "strategy" not in definition
        # The stream's template shows a Lags step as an example of context.
        steps = ["lags"] if item["id"] == "adaptive_stream" else []
        assert identifiers == [
            "input",
            *steps,
            "detector",
            "calibrate",
            "policy",
            "output",
        ]
        # Every step has a place on the canvas, in the order it runs.
        columns = [
            item["layout"]["nodes"][identifier]["x"] for identifier in identifiers
        ]
        assert columns == sorted(set(columns))


def _largest(steps: int) -> dict:
    """The adaptive template with a chain of ``steps`` pass-through steps."""
    data = template("adaptive_stream").model_dump(mode="json")
    chain = [f"step_{index}" for index in range(steps)]
    data["nodes"] += [
        {"id": identifier, "kind": "transform", "component": "features.passthrough"}
        for identifier in chain
    ]
    path = ["input", *chain, "detector"]
    data["edges"] = [edge for edge in data["edges"] if edge["target"] != "detector"] + [
        {"source": source, "target": target} for source, target in pairwise(path)
    ]
    return data


def test_a_design_holds_65_steps_with_its_calibration_step():
    largest = _largest(60)
    assert len(PipelineDefinition.model_validate(largest).nodes) == 65
    largest["nodes"].append(
        {"id": "extra", "kind": "transform", "component": "features.passthrough"}
    )
    with pytest.raises(ValueError, match="at most 65"):
        PipelineDefinition.model_validate(largest)
