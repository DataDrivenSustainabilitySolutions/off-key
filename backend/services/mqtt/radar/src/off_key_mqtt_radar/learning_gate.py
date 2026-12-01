"""The design's learning policy: which scored observations the detectors learn."""

from off_key_core.schemas.pipelines import LearningPolicy, LearnSkippingAlarms


class LearningGate:
    """Decides for each scored observation whether the detectors learn it.

    It keeps the crossings in a row, so it belongs in a run's checkpoint.
    """

    def __init__(self, policy: LearningPolicy) -> None:
        self.policy = policy
        self.crossings = 0
        # The crossings went on long enough to count as the new normal.
        self.accepting = False

    def admits(self, crossed: bool) -> bool:
        """Whether an observation whose score did or did not cross is learned."""
        if not isinstance(self.policy, LearnSkippingAlarms):
            return True
        if not crossed:
            self.crossings = 0
            self.accepting = False
            return True
        self.crossings += 1
        if self.crossings >= self.policy.accept_after:
            self.accepting = True
        return self.accepting
