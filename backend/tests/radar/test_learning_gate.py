"""The design's learning policy decides which scored observations are learned."""

from off_key_core.schemas.pipelines import LearnEverything, LearnSkippingAlarms
from off_key_mqtt_radar.learning_gate import LearningGate


def test_learning_everything_admits_every_observation():
    gate = LearningGate(LearnEverything())
    assert all(gate.admits(crossed) for crossed in [True, False, True, True])


def test_crossings_are_withheld_until_they_outlast_accept_after():
    gate = LearningGate(LearnSkippingAlarms(kind="skip_alarms", accept_after=3))
    assert [gate.admits(crossed) for crossed in [True, True, True, True]] == [
        False,
        False,
        True,
        True,
    ]
    # A score back below the boundary ends the new normal; crossings count anew.
    assert gate.admits(False)
    assert [gate.admits(True), gate.admits(True)] == [False, False]
