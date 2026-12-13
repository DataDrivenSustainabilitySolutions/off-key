"""Adapters that fit Aberrant's learned steps into a compiled pipeline graph."""

from contextlib import contextmanager

from aberrant.transform import (
    Passthrough,
)
from off_key_core.models.pipeline_scope import (
    StepScope,
)


class Prepared(Passthrough):
    """Hand one Prepare-stage node's features to the learned graph.

    The learned graph's input holds every feature crossing the stage cut as
    <node>.<feature>; this node picks one node's features under their names.
    """

    def __init__(self, node_id: str, names: list[str]):
        self.prefix = f"{node_id}."
        self.names = tuple(names)

    def transform_one(self, x):
        return {name: x[self.prefix + name] for name in self.names}


class NamedProjection:
    """Adapt public projection output names to canonical graph-scoped names."""

    def __init__(self, projection, names: list[str]):
        self.projection = projection
        self.names = tuple(names)

    @property
    def readiness(self):
        return self.projection.readiness

    def learn_one(self, data):
        self.projection.learn_one(data)

    def transform_one(self, data):
        transformed = self.projection.transform_one(data)
        return {
            name: transformed[f"component_{index}"]
            for index, name in enumerate(self.names)
        }

    @contextmanager
    def learning_transaction(self, data):
        with self.projection.learning_transaction(data):
            yield


class ScopedStep:
    """Run a learned step on the features it uses; the others pass unchanged.

    Elementwise steps replace their features in place or add renamed copies;
    projections drop the features they use, unless they add, and append their
    components. The order matches the compiled feature names.
    """

    def __init__(self, transformer, scope: StepScope):
        self.transformer = transformer
        self.selected = scope.selected
        self.add = scope.add
        self.elementwise = scope.elementwise
        # Where each used feature's value goes: in place, or to its added name.
        self.targets = dict(
            zip(
                scope.selected,
                scope.added if scope.add else scope.selected,
                strict=False,
            )
        )

    @property
    def readiness(self):
        return self.transformer.readiness

    def _used(self, data: dict[str, float]) -> dict[str, float]:
        return {name: data[name] for name in self.selected}

    def learn_one(self, data):
        self.transformer.learn_one(self._used(data))

    def transform_one(self, data):
        output = self.transformer.transform_one(self._used(data))
        if self.elementwise:
            # Updating a key keeps its position; added names are appended in order.
            return {
                **data,
                **{self.targets[name]: output[name] for name in self.selected},
            }
        used = set(self.selected)
        kept = data if self.add else {k: v for k, v in data.items() if k not in used}
        return {**kept, **output}

    @contextmanager
    def learning_transaction(self, data):
        with self.transformer.learning_transaction(self._used(data)):
            yield


__all__ = [
    "NamedProjection",
    "Prepared",
    "ScopedStep",
]
