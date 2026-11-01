"""Calibration steps that keep adapting, and the exceedance rule on them.

The methods come from aberrant.calibration through a generated catalog. A
policy fits its calibration step: the fixed split gives exact p-values and a
frozen threshold, an adapting method gives a boundary for the exceedance rule.
"""

import math

import pytest
from aberrant import __version__
from aberrant.calibration import CALIBRATORS as RUNTIME
from aberrant.calibration import ScoreCalibrator
from aberrant.calibration._extreme import MIN_SCORES
from off_key_core.models.pipeline_calibration import (
    CALIBRATION_CATALOG,
    CALIBRATION_MODELS,
    CALIBRATORS,
    TAIL_FIT_METHODS,
    TAIL_FIT_SCORES,
    automatic_window,
    calibrator_id,
    minimum_window,
)
from off_key_core.models.pipeline_catalog import pipeline_catalog
from off_key_core.models.pipelines import (
    derive_monitoring_config,
    pipeline_components,
    validate_pipeline,
)
from off_key_core.schemas.pipeline_versions import derived_strategy
from off_key_core.schemas.radar import AdaptiveStreamConfig, StaticBaselineConfig
from off_key_mqtt_radar.calibration_catalog import generate_calibration_catalog

from tests.support.boundary_pipeline import boundary_definition
from tests.support.fused_pipeline import fused_definition

SHAPES = [("forest",), ("mad",), ("forest", "mad")]


def issues(definition):
    return [
        (item.code, item.node_id, item.severity)
        for item in validate_pipeline(definition).issues
    ]


def test_the_generated_catalog_matches_the_pinned_runtime():
    assert CALIBRATION_CATALOG["aberrant_version"] == __version__
    assert generate_calibration_catalog() == CALIBRATION_CATALOG
    assert list(CALIBRATORS) == list(RUNTIME)


def test_every_method_is_a_calibration_step_with_its_own_settings():
    components = {item.id: item for item in pipeline_components()}

    for method, spec in CALIBRATORS.items():
        component = components[f"calibrate.{method}"]
        assert (component.kind, component.label) == ("calibration", spec["name"])
        assert (component.input_type, component.output_type) == ("scores", "p_values")
        assert calibrator_id(component.id) == method
        fields = {item.name: item for item in component.fields}
        assert list(fields) == [
            "alpha",
            *spec["parameters"]["properties"],
            "fusion",
        ]
        assert fields["alpha"].default == 0.01
        defaults = CALIBRATION_MODELS[component.id]().model_dump()
        # The runtime takes what the control plane offers.
        ScoreCalibrator(
            method,
            alpha=defaults.pop("alpha"),
            window_size=100,
            **{key: value for key, value in defaults.items() if key != "fusion"},
        )
    assert calibrator_id("calibrate.fixed_split") is None
    assert calibrator_id("calibrate.unknown") is None
    rule = components["policy.exceedance"]
    assert (rule.kind, rule.input_type) == ("policy", "p_values")
    assert [item.name for item in rule.fields] == ["consecutive"]


def test_the_editor_is_offered_every_calibration_step_and_what_it_holds():
    catalog = pipeline_catalog()
    offered = {item.id: item for item in catalog.components}

    assert [item.id for item in catalog.components] == [
        item.id for item in pipeline_components()
    ]
    assert "policy.exceedance" in offered
    fixed = offered["calibrate.fixed_split"]
    assert (fixed.family, fixed.coverage, fixed.reference) == (
        "conformal",
        "exchangeable",
        None,
    )
    for method, spec in CALIBRATORS.items():
        component = offered[f"calibrate.{method}"]
        assert (component.family, component.coverage, component.reference) == (
            spec["family"],
            spec["coverage"],
            spec["reference"],
        )
    assert all(
        item.family is None for item in offered.values() if item.kind != "calibration"
    )


@pytest.mark.parametrize("detectors", SHAPES)
def test_the_exceedance_rule_runs_over_any_detectors(detectors):
    result = validate_pipeline(boundary_definition(detectors))

    assert result.valid, result.issues
    assert [item.code for item in result.issues] in (
        [],
        ["point_detector_without_time"],
    )


@pytest.mark.parametrize(
    ("policy", "reason"),
    [
        ("policy.martingale", "exact"),
        ("policy.quantile", "fixed split"),
    ],
)
@pytest.mark.parametrize("detectors", [("forest",), ("mad",)])
def test_a_fixed_split_policy_refuses_an_adapting_step(policy, reason, detectors):
    result = validate_pipeline(boundary_definition(detectors, policy=policy))
    found = [item for item in result.issues if item.code == "calibration"]

    assert not result.valid
    assert [item.node_id for item in found] == ["policy"]
    assert reason in found[0].message
    assert "With ACI, use the exceedance rule." in found[0].message


def test_the_exceedance_rule_refuses_the_fixed_split():
    result = validate_pipeline(
        boundary_definition(("mad",), calibration="calibrate.fixed_split", params={})
    )
    found = [item for item in result.issues if item.code == "calibration"]

    assert not result.valid
    assert [item.node_id for item in found] == ["policy"]
    assert "use the calibrated score threshold" in found[0].message


@pytest.mark.parametrize(
    ("params", "path"),
    [
        ({"alpha": 0.0}, ["alpha"]),
        ({"alpha": 1.0}, ["alpha"]),
        ({"alpha": 0.1, "gamma": -1.0}, ["gamma"]),
        ({"alpha": 0.1, "threshold": 0.9}, ["threshold"]),
    ],
)
def test_a_setting_the_method_does_not_take_is_refused(params, path):
    result = validate_pipeline(boundary_definition(("mad",), params=params))
    found = [item for item in result.issues if item.node_id == "calibrate"]

    assert not result.valid
    assert [item.parameter_path for item in found] == [path]


def test_the_rule_counts_at_least_one_exceedance():
    assert validate_pipeline(
        boundary_definition(
            ("mad",), policy_params={"consecutive": 5}, calibration_window=50
        )
    ).valid
    result = validate_pipeline(
        boundary_definition(("mad",), policy_params={"consecutive": 0})
    )

    assert [(item.node_id, item.parameter_path) for item in result.issues] == [
        ("policy", ["consecutive"])
    ]


@pytest.mark.parametrize(
    ("detectors", "calibration", "params", "needed"),
    [
        # 2 / 0.01 - 1 scores put the boundary below the window's largest score.
        (("mad",), "calibrate.aci", {"alpha": 0.01}, 199),
        (("mad",), "calibrate.split", {"alpha": 0.05}, 39),
        # The demo's traffic monitor: 720 scores at 0.002 made the boundary
        # the largest score of the last two hours.
        (("mad",), "calibrate.split", {"alpha": 0.002}, 999),
        # Two detectors under max each reach the top rank once in n scores.
        (("forest", "mad"), "calibrate.aci", {"alpha": 0.01}, 399),
        (("forest", "mad"), "calibrate.aci", {"alpha": 0.01, "fusion": "mean"}, 199),
        # Ranks need the window whatever the method.
        (("forest", "mad"), "calibrate.pid", {"alpha": 0.01}, 399),
        # Below the scores of a tail fit, SPOT is the window's own quantile.
        (("mad",), "calibrate.spot", {"alpha": 0.01}, 50),
        (("mad",), "calibrate.dspot", {"alpha": 0.001}, 50),
        (("mad",), "calibrate.spot", {"alpha": 0.1}, 19),
    ],
)
def test_a_window_whose_boundary_is_its_largest_score_does_not_run(
    detectors, calibration, params, needed
):
    method = calibration.removeprefix("calibrate.")
    fusion = params.get("fusion", "max")
    assert minimum_window(method, params["alpha"], len(detectors), fusion) == needed

    def run(window):
        return validate_pipeline(
            boundary_definition(
                detectors,
                calibration=calibration,
                params=params,
                calibration_window=window,
            )
        )

    short = run(needed - 1)
    assert not short.valid
    found = [
        item
        for item in short.issues
        if item.code not in {"point_detector_without_time", "step_size"}
    ]
    assert [
        (item.code, item.node_id, item.severity, item.parameter_path) for item in found
    ] == [("calibration_window", "calibrate", "error", None)]
    assert f"{needed:,} calibration observations" in found[0].message
    assert "one spike lifts it" in found[0].message
    # Why two detectors under max need twice the window is said too.
    assert ("detectors combined by max" in found[0].message) == (
        len(detectors) > 1 and fusion == "max"
    )
    assert all(
        item.code in {"point_detector_without_time", "step_size"}
        for item in run(needed).issues
    )


@pytest.mark.parametrize(("spikes", "boundary"), [(1, 37.0), (2, 1000.0)])
def test_one_spike_no_longer_sets_the_boundary(spikes, boundary):
    """At the smallest window allowed, the boundary is the second largest score."""
    alpha = 0.05
    window = minimum_window("split", alpha, 1, "max")
    calibrator = ScoreCalibrator("split", alpha=alpha, window_size=window)
    scores = [*map(float, range(window - spikes)), *[1000.0] * spikes]
    for key, score in enumerate(scores):
        calibrator.predict(key)
        calibrator.update(key, score)

    assert calibrator.predict(len(scores)) == boundary
    # One score fewer and the spike is the boundary.
    short = ScoreCalibrator("split", alpha=alpha, window_size=window - 1)
    for key, score in enumerate(scores[1:]):
        short.predict(key)
        short.update(key, score)
    assert short.predict(window) == 1000.0


def test_more_exceedances_in_a_row_need_as_many_above_the_boundary_in_the_window():
    def run(consecutive, window=20):
        return validate_pipeline(
            boundary_definition(
                ("mad",),
                params={"alpha": 0.1},
                policy_params={"consecutive": consecutive},
                calibration_window=window,
            )
        )

    # 0.1 x 20 lets about 2 scores of the window above the boundary.
    assert run(2).issues == []
    short = run(3)
    assert not short.valid
    assert [(item.code, item.node_id) for item in short.issues] == [
        ("calibration_window", "calibrate")
    ]
    message = short.issues[0].message
    assert "needs at least 30 calibration observations; 20 are set" in message
    assert "An alarm takes 3 scores in a row above the boundary" in message
    # The window alone is long enough, so no spike is blamed.
    assert "one spike" not in message
    assert run(3, window=30).issues == []


def test_the_warning_writes_a_small_alarm_rate_out():
    # One alarm a week at an observation every five seconds.
    result = validate_pipeline(
        boundary_definition(
            ("mad",), calibration="calibrate.aci", params={"alpha": 8.2672e-06}
        )
    )

    assert result.issues[0].message.startswith(
        "One score in 120,960 above the boundary needs at least 241,919 "
        "calibration observations"
    )


def test_an_extreme_value_method_fits_its_tail_from_as_many_scores_as_aberrant():
    assert TAIL_FIT_SCORES == MIN_SCORES
    assert {"spot", "dspot"} == TAIL_FIT_METHODS


def test_a_method_that_tracks_the_boundary_itself_needs_no_window():
    assert minimum_window("pid", 0.001, 1, "max") == 1
    result = validate_pipeline(
        boundary_definition(
            ("mad",), calibration="calibrate.pid", params={"alpha": 0.001}
        )
    )

    assert result.valid and result.issues == []


def test_a_design_of_one_lane_can_take_a_step_that_adapts():
    definition = fused_definition("adaptive_stream", fusion="mean", quantile=0.99)
    for node in definition.nodes:
        if node.kind == "calibration":
            node.component, node.params = "calibrate.aci", {"alpha": 0.2}
        if node.kind == "policy":
            node.component, node.params = "policy.exceedance", {}

    assert issues(definition) == []


@pytest.mark.parametrize(
    ("detectors", "settings", "model_type"),
    [
        (("forest",), StaticBaselineConfig, "pyod_iforest"),
        (
            ("mad",),
            AdaptiveStreamConfig,
            "aberrant_moving_mad",
        ),
        (
            ("forest", "mad"),
            AdaptiveStreamConfig,
            "aberrant_moving_mad",
        ),
    ],
)
def test_the_run_takes_its_windows_from_the_design(detectors, settings, model_type):
    monitoring = derive_monitoring_config(
        boundary_definition(
            detectors, policy_params={"consecutive": 3}, calibration_window=40
        )
    )

    assert isinstance(monitoring, settings)
    assert monitoring.model_type == model_type
    assert monitoring.training_window_size == 30
    assert monitoring.calibration_window_size == 40
    # The rule's own settings stay in the graph: the defaults are untouched.
    defaults = settings(model_type=model_type, model_params=monitoring.model_params)
    policy = (
        "threshold_config"
        if settings is AdaptiveStreamConfig
        else ("martingale_config")
    )
    assert getattr(monitoring, policy) == getattr(defaults, policy)


def test_a_lane_follows_from_how_the_steps_learn():
    def lane(*components):
        return derived_strategy([{"component": item} for item in components])

    forest, mad = (
        "detector:pyod_iforest",
        ("detector:aberrant_moving_mad"),
    )
    assert lane(forest, "static.standard_scaler") == "static_baseline"
    assert lane(mad, "adaptive.standard_scaler") == "adaptive_stream"
    assert lane(forest, mad) is None
    assert lane("source.aligned") is None


def test_the_alarm_rate_is_a_share_strictly_between_none_and_all():
    model = CALIBRATION_MODELS["calibrate.aci"]

    assert math.isclose(model().alpha, 0.01)
    for value in (0, 1, -0.1, 1.5):
        with pytest.raises(ValueError):
            model(alpha=value)


def test_an_automatic_window_holds_about_five_scores_above_the_boundary():
    # One in 3,600: five above it take 18,000 scores, two take 7,200.
    alpha = 1 / 3600
    assert minimum_window("split", alpha, 1, "max") == 7199
    assert automatic_window("split", alpha, 1, "max") == 17999
    # Never below the minimum, whatever sets it.
    assert automatic_window("split", 0.1, 1, "max", consecutive=8) == 80
    # Ranks of two detectors under max reach the top twice as often.
    assert automatic_window("aci", 0.01, 2, "max") == 999
    # A tail fit reaches beyond its window.
    assert automatic_window("spot", 1e-5, 1, "max") == TAIL_FIT_SCORES


def test_the_compiled_design_carries_the_automatic_window():
    definition = boundary_definition(
        ("mad",), calibration="calibrate.split", params={"alpha": 0.01}
    )
    definition.settings.calibration_window_automatic = True
    result = validate_pipeline(definition)

    assert result.valid, result.issues
    assert result.definition.settings.calibration_window_size == 499
    # How the window was chosen is no part of what runs.
    fixed = boundary_definition(
        ("mad",),
        calibration="calibrate.split",
        params={"alpha": 0.01},
        calibration_window=499,
    )
    assert validate_pipeline(fixed).fingerprint == result.fingerprint
    # A design that leaves it manual keeps its window, and says nothing of it.
    assert "calibration_window_automatic" not in fixed.model_dump()["settings"]


@pytest.mark.parametrize(
    ("calibration", "gamma", "window", "warned"),
    [
        # ACI's own step of 0.01 at a rate of 0.01: one exceedance sends its
        # aim below the 2 / 361 the window resolves.
        ("calibrate.aci", 0.01, 360, True),
        ("calibrate.aci", 0.001, 360, False),
        # At the smallest window there is no room at all.
        ("calibrate.aci", 0.001, 199, True),
        ("calibrate.bocpd_aci", 0.02, 360, True),
        ("calibrate.bocpd_aci", 0.001, 360, False),
    ],
)
def test_a_step_size_that_silences_aci_after_one_alarm_is_warned_about(
    calibration, gamma, window, warned
):
    result = validate_pipeline(
        boundary_definition(
            ("mad",),
            calibration=calibration,
            params={"alpha": 0.01, "gamma": gamma},
            calibration_window=window,
        )
    )
    found = [item for item in result.issues if item.code == "step_size"]

    assert result.valid
    assert bool(found) == warned
    if found:
        assert found[0].parameter_path == ["gamma"]
        assert "for up to about 100 observations" in found[0].message


def test_aci_defaults_to_a_step_that_suits_the_default_alarm_rate():
    result = validate_pipeline(
        boundary_definition(("mad",), params={"alpha": 0.01}, calibration_window=360)
    )

    calibrate = next(node for node in result.definition.nodes if node.id == "calibrate")
    assert calibrate.params["gamma"] == 0.001
    assert result.issues == []
