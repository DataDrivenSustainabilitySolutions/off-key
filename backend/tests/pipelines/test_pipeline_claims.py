"""Pure claim rules shared by direct RADAR starts and pipeline activations."""

from types import SimpleNamespace

from off_key_core.db.pipeline_claims import (
    claim_owners,
    claimed_reading_ids,
    first_reading_overlap,
)
from off_key_domain.services.orchestration.radar_queries import _public_status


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


def test_claimed_reading_ids_reads_component_graph_bindings():
    record = SimpleNamespace(
        launch_config={
            "component_graph": {
                "bindings": [
                    {"reading_id": "reading-1", "input_key": "temperature"},
                    {"reading_id": "reading-2", "input_key": "pressure"},
                    {"reading_id": "reading-1", "input_key": "temperature"},
                ]
            }
        }
    )
    assert claimed_reading_ids(record) == ["reading-1", "reading-2"]


def test_public_status_maps_component_graph_input_keys_to_reading_ids():
    status = {
        "stage": "operational",
        "activity": {
            "stale_after_seconds": {"temperature": 60.0},
            "missing_sensors": ["temperature"],
            "stale_sensors": [],
        },
    }
    launch = {
        "component_graph": {
            "bindings": [{"reading_id": "reading-1", "input_key": "temperature"}]
        }
    }
    public = _public_status(status, launch)
    assert public["activity"]["missing_reading_ids"] == ["reading-1"]
    assert public["activity"]["stale_after_seconds"] == {"reading-1": 60.0}
