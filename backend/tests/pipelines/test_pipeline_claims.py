"""Pure claim rules shared by direct RADAR starts and pipeline activations."""

from types import SimpleNamespace

from off_key_core.db.pipeline_claims import claim_owners, first_reading_overlap


def test_first_reading_overlap_returns_the_first_shared_reading_id():
    assert first_reading_overlap(["r-1", "r-2"], ["r-3", "r-2"]) == "r-2"
    assert first_reading_overlap(["r-1"], ["r-2", "r-3"]) is None
    assert first_reading_overlap([], ["r-1"]) is None


def test_claim_owners_count_targets_once_and_release_replaced_services():
    active = [SimpleNamespace(id=name) for name in ("old", "steady", "replaced")]
    pending = [SimpleNamespace(service_id="new", predecessor_service_id="old")]

    # A replacement holds one slot: the target counts, its predecessor does not.
    assert claim_owners(active, pending) == {"steady", "replaced", "new"}
    assert claim_owners(active, pending, released=["replaced"]) == {"steady", "new"}
    assert claim_owners(active, []) == {"old", "steady", "replaced"}
