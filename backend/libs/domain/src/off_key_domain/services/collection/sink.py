"""Shared durable TimescaleDB commit sink for both pull and push ingestion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from off_key_core.db.locks import TELEMETRY_LOG_LOCK
from off_key_core.db.models import CollectionState, Telemetry
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class TelemetryCommitResult:
    """Exact row counts from one durable commit under TELEMETRY_LOG_LOCK."""

    inserted: int
    deduplicated: int
    state_rows: int


class TelemetrySink:
    """Commits telemetry batches and latest reading state in one transaction.

    Both pull collection (TelemetryWriter) and push ingestion (PushIngestService)
    write through this primitive so every row observes TELEMETRY_LOG_LOCK
    commit-order visibility for RADAR, (reading_id, timestamp) deduplication,
    and monotonic collection_state updates.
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
        inserted = 0
        if telemetry_rows:
            # Log positions are taken under this lock until transaction commit.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": TELEMETRY_LOG_LOCK},
            )
            stmt = insert(Telemetry).values(telemetry_rows)
            stmt = stmt.on_conflict_do_nothing(
                index_elements=["reading_id", "timestamp"]
            )
            result = cast(CursorResult[Any], await session.execute(stmt))
            rowcount = result.rowcount
            inserted = (
                len(telemetry_rows)
                if rowcount is None or rowcount < 0
                else int(rowcount)
            )
        if state_rows:
            state_stmt = insert(CollectionState).values(state_rows)
            state_stmt = state_stmt.on_conflict_do_update(
                index_elements=["reading_id"],
                set_={
                    key: getattr(state_stmt.excluded, key)
                    for key in ("value", "received_at", "event_time", "is_snapshot")
                },
                where=state_stmt.excluded.received_at >= CollectionState.received_at,
            )
            await session.execute(state_stmt)
        deduplicated = max(0, len(telemetry_rows) - inserted)
        return TelemetryCommitResult(
            inserted=inserted,
            deduplicated=deduplicated,
            state_rows=len(state_rows),
        )
