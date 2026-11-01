"""The design's learning policy decides which scored observations are learned."""

from off_key_core.schemas.pipelines import LearnEverything, LearnSkippingAlarms
from off_key_mqtt_radar.learning_gate import LearningGate


def test_learning_everything_admits_every_observation():
    gate = LearningGate(LearnEverything())
    assert [gate.admit(crossed, index) for index, crossed in enumerate([1, 0, 1])] == [
        [0],
        [1],
        [2],
    ]


def test_a_lasting_change_is_learned_from_its_first_held_observation():
    gate = LearningGate(LearnSkippingAlarms(kind="skip_alarms", accept_after=3))
    assert [gate.admit(True, index) for index in range(4)] == [[], [], [0, 1, 2], [3]]
    # A score back below the boundary ends the new normal; crossings count anew.
    assert gate.admit(False, 4) == [4]
    assert [gate.admit(True, 5), gate.admit(True, 6)] == [[], []]


def test_a_short_crossing_is_never_learned():
    gate = LearningGate(LearnSkippingAlarms(kind="skip_alarms", accept_after=3))
    assert [gate.admit(True, 0), gate.admit(True, 1), gate.admit(False, 2)] == [
        [],
        [],
        [2],
    ]
    assert gate.held == []
