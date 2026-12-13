"""Shared durable TimescaleDB commit sink for both pull and push ingestion."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.models import CollectionState, Telemetry
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from .samples import Sample, TelemetryColumns

SampleKey = tuple[str, datetime]
MICROSECOND = timedelta(microseconds=1)
# A statement carries at most 32,767 bind parameters; a row binds six.
ROWS_PER_STATEMENT = 5_000
# How far past a shared event time a differing sample may move. A source would
# need a million distinct values on one timestamp to exhaust it.
SHARED_TIMESTAMP_SPAN = timedelta(seconds=1)


@dataclass(frozen=True)
class TelemetryCommitResult:
    """Exact row counts from one durable commit under TELEMETRY_LOG_LOCK.

    ``shifted`` counts the inserted samples that shared their reading and
    event time with a different value and were stored a few microseconds later.
    """

    inserted: int
    deduplicated: int
    state_rows: int
    shifted: int = 0


def _key(reading_id: str, timestamp: datetime) -> SampleKey:
    return (reading_id, timestamp.astimezone(UTC))


def _telemetry_row(sample: Sample) -> dict[str, object]:
    value, value_bool, value_text = sample.telemetry_columns()
    return {
        "reading_id": sample.reading_id,
        "timestamp": sample.event_time,
        "received_at": sample.received_at,
        "value": value,
        "value_bool": value_bool,
        "value_text": value_text,
    }


def _state_rank(sample: Sample) -> tuple[bool, datetime, datetime]:
    return (not sample.snapshot, sample.event_time, sample.received_at)


def _latest_state(samples: Sequence[Sample]) -> list[Sample]:
    """The newest sample per reading: live before snapshot, then by event time."""
    winners: dict[str, Sample] = {}
    for sample in samples:
        current = winners.get(sample.reading_id)
        if current is None or _state_rank(sample) > _state_rank(current):
            winners[sample.reading_id] = sample
    return list(winners.values())


class TelemetrySink:
    """Commits samples to history and latest reading state in one transaction.

    Pull collection (TelemetryWriter) and push ingestion (PushIngestService)
    both write through here, so every row observes TELEMETRY_LOG_LOCK
    commit-order visibility for RADAR, the same deduplication, and the same
    monotonic ``collection_state`` update.
    """

    @staticmethod
    async def write_in_transaction(
        session: AsyncSession, samples: Sequence[Sample]
    ) -> TelemetryCommitResult:
        """Write ``samples`` inside the caller's transaction.

        The caller owns commit and rollback, so push ingestion can store its
        idempotency key atomically with the samples.
        """
        live = [sample for sample in samples if not sample.snapshot]
        placement = Placement()
        if live:
            # Log positions are taken under this lock until transaction commit.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": TELEMETRY_LOG_LOCK},
            )
            placement = await _place(session, live)

        state = _latest_state(
            [sample for sample in samples if sample.snapshot] + placement.stored
        )
        if state:
            await session.execute(_state_upsert(state))
        return TelemetryCommitResult(
            inserted=len(placement.stored),
            deduplicated=placement.duplicates,
            shifted=placement.shifted,
            state_rows=len(state),
        )


@dataclass
class Placement:
    """Where a batch's live samples went: stored, or repeats of stored rows."""

    stored: list[Sample] = field(default_factory=list)
    duplicates: int = 0
    shifted: int = 0


async def _insert(session: AsyncSession, samples: Sequence[Sample]) -> set[SampleKey]:
    inserted: set[SampleKey] = set()
    for start in range(0, len(samples), ROWS_PER_STATEMENT):
        stmt = (
            insert(Telemetry)
            .values(
                [
                    _telemetry_row(sample)
                    for sample in samples[start : start + ROWS_PER_STATEMENT]
                ]
            )
            .on_conflict_do_nothing(index_elements=["reading_id", "timestamp"])
            .returning(Telemetry.reading_id, Telemetry.timestamp)
        )
        inserted.update(
            _key(reading_id, timestamp)
            for reading_id, timestamp in (await session.execute(stmt)).all()
        )
    return inserted


async def _place(session: AsyncSession, samples: Sequence[Sample]) -> Placement:
    """Store each sample once; a sample is a repeat only if its value matches.

    A sample whose reading and event time are taken by a different value is
    kept at the next free microsecond, in arrival order. Replaying the same
    samples walks the same slots and finds them taken by equal values, so
    redelivered samples stay duplicates.
    """
    first: dict[SampleKey, Sample] = {}
    later: list[Sample] = []
    for sample in samples:
        key = _key(sample.reading_id, sample.event_time)
        if key in first:
            later.append(sample)
        else:
            first[key] = sample
    inserted = await _insert(session, list(first.values()))
    placement = Placement(
        stored=[sample for key, sample in first.items() if key in inserted]
    )
    conflicts = [sample for key, sample in first.items() if key not in inserted] + later
    if not conflicts:
        return placement

    taken = await _taken_slots(session, conflicts)
    moved: list[Sample] = []
    for sample in conflicts:
        columns = sample.telemetry_columns()
        slot = sample.event_time
        end = slot + SHARED_TIMESTAMP_SPAN
        while slot < end and taken.get(_key(sample.reading_id, slot)) not in (
            None,
            columns,
        ):
            slot += MICROSECOND
        key = _key(sample.reading_id, slot)
        if slot >= end or taken.get(key) == columns:
            placement.duplicates += 1
            continue
        taken[key] = columns
        moved.append(replace(sample, event_time=slot))
    if moved:
        await _insert(session, moved)
        placement.stored.extend(moved)
        placement.shifted = len(moved)
    return placement


async def _taken_slots(
    session: AsyncSession, samples: Sequence[Sample]
) -> dict[SampleKey, TelemetryColumns]:
    """Stored values per slot in each conflicting reading's search span."""
    spans: dict[str, tuple[datetime, datetime]] = {}
    for sample in samples:
        low, high = spans.get(sample.reading_id, (sample.event_time, sample.event_time))
        spans[sample.reading_id] = (
            min(low, sample.event_time),
            max(high, sample.event_time),
        )
    rows = await session.execute(
        select(
            Telemetry.reading_id,
            Telemetry.timestamp,
            Telemetry.value,
            Telemetry.value_bool,
            Telemetry.value_text,
        ).where(
            or_(
                *(
                    and_(
                        Telemetry.reading_id == reading_id,
                        Telemetry.timestamp >= low,
                        Telemetry.timestamp < high + SHARED_TIMESTAMP_SPAN,
                    )
                    for reading_id, (low, high) in spans.items()
                )
            )
        )
    )
    return {
        _key(reading_id, timestamp): (value, value_bool, value_text)
        for reading_id, timestamp, value, value_bool, value_text in rows.all()
    }


def _state_upsert(samples: Sequence[Sample]):
    """One row per reading; a batch names far fewer readings than rows."""
    stmt = insert(CollectionState).values(
        [
            {
                "reading_id": sample.reading_id,
                "value": sample.value,
                "received_at": sample.received_at,
                "event_time": sample.event_time,
                "is_snapshot": sample.snapshot,
            }
            for sample in samples
        ]
    )
    incoming_time = func.coalesce(stmt.excluded.event_time, stmt.excluded.received_at)
    current_time = func.coalesce(
        CollectionState.event_time, CollectionState.received_at
    )
    return stmt.on_conflict_do_update(
        index_elements=["reading_id"],
        set_={
            key: getattr(stmt.excluded, key)
            for key in ("value", "received_at", "event_time", "is_snapshot")
        },
        where=or_(
            and_(
                CollectionState.is_snapshot.is_(True),
                stmt.excluded.is_snapshot.is_(False),
            ),
            and_(
                or_(
                    CollectionState.is_snapshot.is_(True),
                    stmt.excluded.is_snapshot.is_(False),
                ),
                incoming_time >= current_time,
            ),
        ),
    )
