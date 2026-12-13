"""How RADAR runs each learned feature step core's catalog offers.

Core decides which steps a design may use. Each step here has one entry that
says how the fitted-once graph builds it, how the streaming graph builds it
and how much learned state it keeps for the memory budget. Prepare steps run
in their own stage and are not listed. tests/pipelines/test_pipeline_runtime_registry.py
keeps this registry and core's catalog in step.
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from struct import calcsize
from typing import Any

import numpy as np
from aberrant.transform import (
    IncrementalPCA,
    Passthrough,
    RandomProjection,
    Rename,
    RollingRobustScaler,
    Select,
)
from aberrant.transform import MinMaxScaler as OnlineMinMaxScaler
from aberrant.transform import StandardScaler as OnlineStandardScaler
from off_key_core.models.pipeline_scope import is_scoped, split_scope, step_scope
from sklearn.decomposition import PCA
from sklearn.preprocessing import MinMaxScaler, RobustScaler, StandardScaler
from sklearn.random_projection import SparseRandomProjection

from .components import NamedProjection, ScopedStep
from .expected import ExpectedValue, OnlineExpectedValue
from .plan import ExecutionPlan

BatchBuilder = Callable[[dict], Any]
OnlineBuilder = Callable[[ExecutionPlan, Any, list[str], dict], Any]
# Learned state as (numeric bytes, retained container bytes), given the node,
# the features it uses and its outputs.
StateEstimator = Callable[[Any, int, int], tuple[int, int]]


@dataclass(frozen=True)
class StepRuntime:
    """One feature step's runtime: how each graph builds it, and its state.

    ``batch`` builds the step for a graph fitted once; ``columns`` marks a
    column operation that graph applies itself, without a fitted object.
    ``online`` builds it for the streaming graph; ``merge`` marks the step the
    streaming graph joins branches with. ``state`` estimates what it keeps
    once it learned, for a step whose state grows with its settings.
    """

    batch: BatchBuilder | None = None
    columns: bool = False
    online: OnlineBuilder | None = None
    merge: bool = False
    state: StateEstimator | None = None

    @property
    def runs_fitted_once(self) -> bool:
        return self.columns or self.batch is not None

    @property
    def runs_streaming(self) -> bool:
        return self.merge or self.online is not None


def _seeded(constructor: Callable[..., Any]) -> BatchBuilder:
    def build(params: dict) -> Any:
        params = dict(params)
        seed = params.pop("seed", None)
        return constructor(random_state=seed, **params)

    return build


def _min_max_scaler(params: dict) -> MinMaxScaler:
    # Normalized params carry feature_range as a JSON list; scikit-learn wants a tuple.
    params = dict(params)
    if "feature_range" in params:
        params["feature_range"] = tuple(params["feature_range"])
    return MinMaxScaler(**params)


def _online(constructor: Callable[..., Any]) -> OnlineBuilder:
    """A streaming step built from its own settings alone."""
    return lambda _plan, _node, _parents, params: constructor(**params)


def _projection(constructor: Callable[..., Any]) -> OnlineBuilder:
    def build(plan: ExecutionPlan, node, parents: list[str], params: dict) -> Any:
        scope = step_scope(node.component, node.params, plan.numeric_names(parents[0]))
        # The components are the step's last output names, after any kept features.
        components = plan.numeric_names(node.id)[len(scope.output_names()) :]
        return NamedProjection(
            constructor(features=list(scope.selected), **params), components
        )

    return build


def _expected_value(plan: ExecutionPlan, node, parents: list[str], params: dict) -> Any:
    scope = step_scope(node.component, node.params, plan.numeric_names(parents[0]))
    # The scope lists the target first, then the features it is expected from.
    return OnlineExpectedValue(
        scope.selected[0],
        scope.added[0],
        len(scope.selected) - 1,
        params["forgetting"],
    )


def _adaptive_pca_allocations(
    samples: int, width: int, components: int
) -> tuple[int, int]:
    """Model Aberrant's owning row arrays, transactional lists and reduced SVD.

    The transaction retains the previous window while initialization creates a
    new shallow list. The lists share their row arrays, so row data is counted
    once. Both pointer capacities include CPython's list overallocation margin.
    Array headers are measured in this target worker's NumPy/Python runtime.
    """
    rank = min(samples, width)
    row_values = samples * width
    # Initialization retains the rows, materializes a dense matrix and computes
    # reduced U/S/Vt. Normalizing S and publishing eigenvalues create new arrays;
    # the projected basis keeps the entire Vt allocation alive through views.
    initialization_values = (
        row_values + samples * width + samples * rank + 2 * rank + rank * width
    ) + components
    # Online updates can retain old/new bases and expand by one component. This
    # includes the explicit covariance/eigenvector matrices and working vectors;
    # LAPACK's implementation-specific native workspace remains additional.
    expanded = components + 1
    online_values = (
        3 * width * expanded + 4 * expanded * expanded + 3 * width + 8 * expanded
    )
    numeric = max(initialization_values, online_values) * np.dtype(float).itemsize
    list_capacity = samples + (samples + 7) // 8 + 6
    lists = 2 * (sys.getsizeof([]) + list_capacity * calcsize("P"))
    vector_header = sys.getsizeof(np.empty(0))
    matrix_header = sys.getsizeof(np.empty((0, 0)))
    # The small fixed allowance covers replaced states, decomposition results
    # and NumPy views in addition to the warm_up independently owned row arrays.
    containers = lists + samples * vector_header + 10 * (vector_header + matrix_header)
    return numeric, containers


def _adaptive_pca_state(node, width: int, outputs: int) -> tuple[int, int]:
    return _adaptive_pca_allocations(node.params["warm_up"], width, outputs)


def _dense_projection(_node, width: int, outputs: int) -> tuple[int, int]:
    return width * outputs * 8, 0


def _rolling_windows(node, width: int, _outputs: int) -> tuple[int, int]:
    """Aberrant keeps one tuple of Python floats per feature and window.

    A learning transaction keeps the previous tuple while the next one and its
    sorted copy exist, so three pointer arrays per feature can be alive.
    """
    window = node.params["window_size"]
    floats = width * window * sys.getsizeof(0.0)
    pointers = width * 3 * (sys.getsizeof(()) + window * calcsize("P"))
    return floats, pointers


def _least_squares(_node, width: int, _outputs: int) -> tuple[int, int]:
    """At most a weight and a centre per feature the step uses."""
    return 2 * width * 8, 0


def _recursive_least_squares(_node, width: int, _outputs: int) -> tuple[int, int]:
    """The covariance of the coefficients, a square matrix of doubles.

    The fit holds one coefficient per feature the target is expected from and
    a constant, as many as the features the step uses. An update builds the
    next covariance from a handful of matrices of that size while the learning
    transaction holds a copy of the fit, so up to eight are alive at once.
    """
    return 8 * width * width * 8, 0


STEPS: dict[str, StepRuntime] = {
    "features.select": StepRuntime(columns=True, online=_online(Select)),
    "features.rename": StepRuntime(columns=True, online=_online(Rename)),
    "features.passthrough": StepRuntime(
        columns=True, online=lambda _plan, _node, _parents, _params: Passthrough()
    ),
    "features.merge": StepRuntime(columns=True, merge=True),
    "static.standard_scaler": StepRuntime(
        batch=lambda params: StandardScaler(**params)
    ),
    "static.min_max_scaler": StepRuntime(batch=_min_max_scaler),
    # Median and interquartile range; a zero range divides by 1, as online.
    "static.robust_scaler": StepRuntime(batch=lambda params: RobustScaler(**params)),
    "static.pca": StepRuntime(batch=_seeded(PCA), state=_dense_projection),
    "static.random_projection": StepRuntime(
        batch=_seeded(SparseRandomProjection), state=_dense_projection
    ),
    # Its settings name features, which the scope hands over target first.
    "static.expected_value": StepRuntime(
        batch=lambda _params: ExpectedValue(), state=_least_squares
    ),
    "adaptive.standard_scaler": StepRuntime(online=_online(OnlineStandardScaler)),
    "adaptive.min_max_scaler": StepRuntime(online=_online(OnlineMinMaxScaler)),
    "adaptive.robust_scaler": StepRuntime(
        online=_online(RollingRobustScaler), state=_rolling_windows
    ),
    "adaptive.uncentered_pca": StepRuntime(
        online=_projection(IncrementalPCA), state=_adaptive_pca_state
    ),
    "adaptive.random_projection": StepRuntime(
        online=_projection(RandomProjection), state=_dense_projection
    ),
    "adaptive.expected_value": StepRuntime(
        online=_expected_value, state=_recursive_least_squares
    ),
}


def batch_component(node) -> Any:
    """The fitted-once object of a step, or None for a column operation."""
    step = STEPS.get(node.component)
    if step is None or not step.runs_fitted_once:
        raise ValueError(f"Unsupported static component: {node.component}")
    if step.batch is None:
        return None
    return step.batch(split_scope(dict(node.params))[1])


def online_component(plan: ExecutionPlan, node, parents: list[str]) -> Any:
    step = STEPS.get(node.component)
    if step is None or step.online is None:
        raise ValueError(f"Unsupported adaptive component: {node.component}")
    transformer = step.online(plan, node, parents, split_scope(dict(node.params))[1])
    # Unscoped steps keep their plain runtime shape, also in checkpoints.
    if not is_scoped(node.component, node.params):
        return transformer
    return ScopedStep(
        transformer,
        step_scope(node.component, node.params, plan.numeric_names(parents[0])),
    )
