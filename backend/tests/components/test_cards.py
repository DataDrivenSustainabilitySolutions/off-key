"""What a component's card may claim."""

from off_key_domain.services.components.cards import card_problems

CARD = {
    "title": "Slow drift",
    "description": "Fires when the level creeps.",
    "role": "rule",
    "category": "drift",
    "version": "0.1.0",
    "inputs": [{"name": "x", "description": "", "type": "value"}],
    "outputs": [{"name": "fired", "description": "", "type": "event"}],
    "settings": [{"name": "size", "description": "", "kind": {"integer": {}}}],
    "learns": False,
}


def test_a_plain_card_passes():
    assert card_problems(CARD) == []


def test_a_role_must_match_the_outputs():
    claimed = CARD | {
        "outputs": [{"name": "score", "description": "", "type": "score"}]
    }
    assert any("a rule gives event" in said for said in card_problems(claimed))
    assert card_problems(claimed | {"role": "model"}) == []
    assert "'boss' is not a role" in card_problems(CARD | {"role": "boss"})


def test_text_and_names_are_bounded():
    said = card_problems(
        CARD
        | {
            "title": "x" * 121,
            "outputs": [{"name": "a.b", "description": "", "type": "event"}] * 2,
            "inputs": [{"name": "x", "description": "y" * 501}] * 17,
        }
    )
    assert any("title is longer" in item for item in said)
    assert any("'a.b' is not" in item for item in said)
    assert any("same name" in item for item in said)
    assert any("at most 16 inputs" in item for item in said)
    assert any("longer than 500" in item for item in said)
    assert card_problems(None) == ["the component gave no card"]
