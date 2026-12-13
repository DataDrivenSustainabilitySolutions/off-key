"""Push request bodies as the ingest route hands them to the service."""

from off_key_domain.services.collection.push_samples import PushItem, parse_push_item


def pushed(samples: list[object]) -> list[PushItem]:
    """Parse JSON sample objects the way `POST /v1/ingest` does."""
    return [parse_push_item(sample) for sample in samples]
