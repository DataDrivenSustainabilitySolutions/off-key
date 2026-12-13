"""Shared durable TimescaleDB commit sink for both pull and push ingestion."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.models import CollectionState, Telemetry
from sqlalchemy import and_, func, or_, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class TelemetryCommitResult:
    """Exact row counts from one durable commit under TELEMETRY_LOG_LOCK."""

    inserted: int
    deduplicated: int
    state_rows: int


def _utc_key(reading_id: Any, timestamp: Any) -> tuple[str, datetime]:
    ts = timestamp
    if isinstance(ts, datetime):
        ts = ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
    return (str(reading_id), cast(datetime, ts))


def _state_rank(row: dict[str, object]) -> tuple[int, datetime, datetime]:
    is_live = 0 if row.get("is_snapshot") else 1
    received = _utc_key("", row["received_at"])[1]
    event = _utc_key("", row.get("event_time") or row["received_at"])[1]
    return (is_live, event, received)


def _dedupe_telemetry_batch(
    telemetry_rows: list[dict[str, object]],
) -> tuple[list[dict[str, object]], int]:
    """First-write-wins dedup within a batch, matching ON CONFLICT DO NOTHING."""
    unique: list[dict[str, object]] = []
    seen: set[tuple[str, datetime]] = set()
    skipped = 0
    for row in telemetry_rows:
        key = _utc_key(row["reading_id"], row["timestamp"])
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        unique.append(row)
    return unique, skipped


def _select_state_updates(
    state_rows: list[dict[str, object]],
    attempted_keys: set[tuple[str, datetime]],
    inserted_keys: set[tuple[str, datetime]],
) -> list[dict[str, object]]:
    """Keep snapshots and state rows whose telemetry row actually inserted."""
    winners: dict[str, dict[str, object]] = {}
    seen_telemetry_keys: set[tuple[str, datetime]] = set()
    for row in state_rows:
        is_snapshot = bool(row.get("is_snapshot"))
        if not is_snapshot:
            key = _utc_key(
                row["reading_id"], row.get("event_time") or row["received_at"]
            )
            if key in attempted_keys:
                if key not in inserted_keys or key in seen_telemetry_keys:
                    continue
                seen_telemetry_keys.add(key)
        rid = str(row["reading_id"])
        existing = winners.get(rid)
        if existing is None or _state_rank(row) > _state_rank(existing):
            winners[rid] = row
    return list(winners.values())


class TelemetrySink:
    """Commits telemetry batches and latest reading state in one transaction.

    Both pull collection (TelemetryWriter) and push ingestion (PushIngestService)
    write through this primitive so every row observes TELEMETRY_LOG_LOCK
    commit-order visibility for RADAR, (reading_id, timestamp) deduplication,
    and duplicate-safe monotonic collection_state updates.
    """

    @staticmethod
    async def write_in_transaction(
        session: AsyncSession,
        telemetry_rows: list[dict[str, object]],
        state_rows: list[dict[str, object]],
    ) -> TelemetryCommitResult:
        """Execute telemetry + collection_state writes inside the caller's transaction.

        The caller owns session.commit() / session.rollback() so push ingestion can
        persist idempotency keys atomically alongside telemetry rows.
        """
        unique_rows, intra_batch_dupes = _dedupe_telemetry_batch(telemetry_rows)
        attempted_keys = {
            _utc_key(row["reading_id"], row["timestamp"]) for row in unique_rows
        }
        inserted_keys: set[tuple[str, datetime]] = set()
        if unique_rows:
            # Log positions are taken under this lock until transaction commit.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": TELEMETRY_LOG_LOCK},
            )
            stmt = (
                insert(Telemetry)
                .values(unique_rows)
                .on_conflict_do_nothing(index_elements=["reading_id", "timestamp"])
                .returning(Telemetry.reading_id, Telemetry.timestamp)
            )
            returned = (await session.execute(stmt)).all()
            inserted_keys = {_utc_key(row[0], row[1]) for row in returned}

        inserted = len(inserted_keys)
        effective_state_rows = _select_state_updates(
            state_rows, attempted_keys, inserted_keys
        )
        if effective_state_rows:
            state_stmt = insert(CollectionState).values(effective_state_rows)
            incoming_time = func.coalesce(
                state_stmt.excluded.event_time, state_stmt.excluded.received_at
            )
            current_time = func.coalesce(
                CollectionState.event_time, CollectionState.received_at
            )
            state_stmt = state_stmt.on_conflict_do_update(
                index_elements=["reading_id"],
                set_={
                    key: getattr(state_stmt.excluded, key)
                    for key in ("value", "received_at", "event_time", "is_snapshot")
                },
                where=or_(
                    and_(
                        CollectionState.is_snapshot.is_(True),
                        state_stmt.excluded.is_snapshot.is_(False),
                    ),
                    and_(
                        or_(
                            CollectionState.is_snapshot.is_(True),
                            state_stmt.excluded.is_snapshot.is_(False),
                        ),
                        incoming_time >= current_time,
                    ),
                ),
            )
            await session.execute(state_stmt)
        deduplicated = intra_batch_dupes + max(0, len(unique_rows) - inserted)
        return TelemetryCommitResult(
            inserted=inserted,
            deduplicated=deduplicated,
            state_rows=len(effective_state_rows),
        )
