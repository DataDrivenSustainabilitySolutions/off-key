"""The design's learning policy: which scored observations the detectors learn."""

from typing import Any

from off_key_core.schemas.pipelines import LearningPolicy, LearnSkippingAlarms


class LearningGate:
    """Decides for each scored observation which observations the detectors learn.

    It keeps the crossings it held back, so it belongs in a run's checkpoint.
    """

    def __init__(self, policy: LearningPolicy) -> None:
        self.policy = policy
        # Observations held back in the current stretch of crossings, in order.
        self.held: list[Any] = []
        # The crossings went on long enough to count as the new normal.
        self.accepting = False

    def admit(self, crossed: bool, observation: Any) -> list[Any]:
        """The observations to learn now, in order; empty while one is held back.

        When a stretch of crossings reaches ``accept_after``, the held ones are
        learned before the current one, so the detectors catch up on the whole
        change instead of starting from its last observation.
        """
        if not isinstance(self.policy, LearnSkippingAlarms):
            return [observation]
        if not crossed:
            self.held = []
            self.accepting = False
            return [observation]
        if self.accepting:
            return [observation]
        if len(self.held) + 1 >= self.policy.accept_after:
            caught_up, self.held = [*self.held, observation], []
            self.accepting = True
            return caught_up
        self.held.append(observation)
        return []
