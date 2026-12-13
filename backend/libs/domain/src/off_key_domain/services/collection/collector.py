"""Unified direct-to-TimescaleDB telemetry collector for MQTT and HTTP sources.

Replaces the legacy two-worker ``tactic -> emqx-main -> mqtt-proxy`` relay with
one fenced worker that connects to external MQTT brokers and HTTP APIs, applies
catalogue sampling/admission policies in ``CollectionBuffer``, and commits
``telemetry`` plus ``collection_state`` atomically via ``TelemetryWriter``.
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from threading import RLock
from typing import Any

from off_key_core.config.logs import logger
from off_key_core.db.base import get_async_engine, get_async_session_local
from off_key_core.db.ingest import SourceCredential
from off_key_core.db.locks import SYSTEM_INGRESS_LOCK
from off_key_core.db.models import CollectionState
from off_key_core.db.system import SystemCollectionConfiguration
from off_key_core.db.worker_ownership import WorkerOwnership
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.collection_status import (
    COLLECTION_APPLIED,
    COLLECTION_APPLYING,
    COLLECTION_DISABLED,
    COLLECTION_ERROR,
    COLLECTION_STARTING,
    INGRESS_APPLIED,
    INGRESS_CONNECTING,
    CollectionWorkerState,
    IngressWorkerState,
)
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    runtime_fingerprint,
)
from off_key_core.utils.arrival_cadence import ArrivalCadence
from off_key_core.utils.payload_decode import MAX_PAYLOAD_BYTES, resolve_pointer
from off_key_core.utils.timestamps import parse_event_timestamp
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...config.system_live import SystemLiveSettings, get_system_live_settings
from ..catalogue.broker_access import (
    DbCredentials,
    ResolvedHttpSource,
    peer,
    resolve_broker,
)
from ..catalogue.source_credentials import load_db_credentials
from ..catalogue.system_live_http import HttpPollWorker
from ..catalogue.system_live_mqtt import LiveMqttWorker
from .buffer import CollectionBuffer
from .diagnostics import CollectionDiagnostics
from .models import CollectionWriteItem, SourceStampToken
from .writer import TelemetryWriter

# A deadline that has always passed: the source client gave up after a refusal.
REFUSED = float("-inf")
# The API asks the collector to retry a broker now by notifying this channel.
RECONNECT_CHANNEL = "off_key_ingress_reconnect"
RETRY_HINT = "It is retried automatically; reconnect to try again now."


def _referenced_credential_refs(
    definition: SystemCollectionDefinition | None,
) -> set[tuple[str, str]]:
    if definition is None:
        return set()
    return {
        (conn.protocol, conn.credential_ref)
        for conn in definition.document.connections
        if conn.protocol != "push" and conn.credential_ref
    }


def _credential_secret_tuple(cred: Any) -> tuple[Any, ...]:
    if cred is None:
        return (None,)
    password = getattr(cred, "password", None)
    token = getattr(cred, "token", None)
    return (
        type(cred),
        getattr(cred, "username", None),
        getattr(cred, "header", None),
        password.get_secret_value() if password is not None else None,
        token.get_secret_value() if token is not None else None,
    )


def _credential_equal(left: Any, right: Any) -> bool:
    return _credential_secret_tuple(left) == _credential_secret_tuple(right)


async def _load_credential_versions(
    session: AsyncSession, refs: set[tuple[str, str]]
) -> dict[tuple[str, str], datetime]:
    """Fetch updated_at timestamps for referenced DB source credentials."""
    if not refs:
        return {}
    ids = {cred_id for _, cred_id in refs}
    rows = (
        await session.execute(
            select(
                SourceCredential.protocol,
                SourceCredential.id,
                SourceCredential.updated_at,
            ).where(SourceCredential.id.in_(ids))
        )
    ).all()
    return {(row[0], row[1]): row[2] for row in rows if (row[0], row[1]) in refs}


async def _installation_key(session: AsyncSession) -> str:
    """A stable name for this database: its cluster's identifier and its name."""
    return await session.scalar(
        text(
            "SELECT system_identifier::text || '/' || current_database() "
            "FROM pg_control_system()"
        )
    )


def mqtt_session_id(installation: str, connection_id: str) -> str:
    """The MQTT client id under which a broker keeps this source's session.

    It is stable across restarts and releases, differs between installations
    that share a broker, and fits MQTT 3.1.1's 23 alphanumeric characters.
    """
    digest = hashlib.sha256(f"{installation}/{connection_id}".encode()).hexdigest()
    return f"abr{digest[:20]}"


def _source_signatures(
    definition: SystemCollectionDefinition | None,
) -> dict[str, tuple]:
    """Per pulled source, everything that decides how its client collects."""
    if definition is None:
        return {}
    streams: dict[str, list] = {}
    for stream in definition.streams(selected_only=True):
        streams.setdefault(stream.source_id, []).append(stream.signature)
    return {
        connection.id: (
            connection.model_dump(exclude={"label"}),
            sorted(streams.get(connection.id, []), key=repr),
        )
        for connection in definition.document.connections
        if connection.protocol != "push"
    }


def _unchanged_sources(
    previous: SystemCollectionDefinition | None, current: SystemCollectionDefinition
) -> frozenset[str]:
    """Sources whose client can keep running across a catalogue change."""
    before = _source_signatures(previous)
    return frozenset(
        connection_id
        for connection_id, signature in _source_signatures(current).items()
        if signature[1] and before.get(connection_id) == signature
    )


def _unchanged_readings(
    previous: SystemCollectionDefinition | None, current: SystemCollectionDefinition
) -> frozenset[str]:
    """Selected readings collected exactly as before a catalogue change."""
    if previous is None:
        return frozenset()
    before = {
        stream.reading_id: stream.signature
        for stream in previous.streams(selected_only=True)
    }
    return frozenset(
        stream.reading_id
        for stream in current.streams(selected_only=True)
        if before.get(stream.reading_id) == stream.signature
    )


def _keeps_session(topics: dict[str, list[Any]]) -> bool:
    """Replay queued messages only when every reading states its own time."""
    return all(
        stream.definition.timestamp_pointer is not None
        for streams in topics.values()
        for stream in streams
    )


class SystemCollector:
    """Single-owner direct collector from external sources to TimescaleDB."""

    def __init__(
        self,
        *,
        access_resolver=None,
        clock: Callable[[], float] = time.monotonic,
        settings: SystemLiveSettings | None = None,
        session_factory: Callable[[], AsyncSession] | None = None,
    ) -> None:
        self.settings = settings or get_system_live_settings()
        self.access_resolver = access_resolver
        self.clock = clock
        self._session_factory = (
            session_factory
            if session_factory is not None
            else (lambda: get_async_session_local()())
        )
        self.guard = RLock()

        self.buffer = CollectionBuffer(
            self.settings.COLLECTION_ORIGINAL_CAPACITY,
            max_past_seconds=self.settings.INGEST_MAX_PAST_SECONDS,
            max_future_seconds=self.settings.INGEST_MAX_FUTURE_SECONDS,
        )
        self.writer = TelemetryWriter(
            self._session_factory,
            batch_size=self.settings.COLLECTION_BATCH_SIZE,
            batch_timeout=self.settings.COLLECTION_FLUSH_INTERVAL_SECONDS,
            retry_base_delay=self.settings.COLLECTION_DB_RETRY_BASE_SECONDS,
            retry_max_delay=self.settings.COLLECTION_DB_RETRY_MAX_SECONDS,
            graceful_shutdown_timeout=self.settings.COLLECTION_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
            on_committed=self._on_committed,
            on_rejected=self._on_rejected,
        )
        self.diagnostics = CollectionDiagnostics(self.buffer, self.writer)

        self.workers: list[Any] = []
        self.states: dict[str, dict[str, Any]] = {}
        self.sources: dict[str, tuple[Any, dict[str, list[Any]]]] = {}
        self.source_workers: dict[str, Any] = {}
        self.attempts: dict[str, object] = {}
        self.deadlines: dict[str, float] = {}
        self.retries: dict[str, float] = {}
        self.failures: dict[str, int] = {}
        self.quiet: set[str] = set()
        self.bindings: dict[str, dict[str, list[Any]]] = {}
        self.readings: dict[str, dict[str, Any]] = {}
        self.cadences: dict[str, ArrivalCadence] = {}
        self._received_at_us: dict[tuple[str, str], int] = {}

        # Ack-after-commit tracking for HTTP timestamp_pointer deduplication:
        # _committed_stamps holds the last durably committed stamp per reading;
        # _waiting_stamps holds the newest in-flight token awaiting DB commit.
        self._committed_stamps: dict[str, str | int | float] = {}
        self._waiting_stamps: dict[str, SourceStampToken] = {}
        self._next_token_id = 0

        self.revision = -1
        self.generation: str | None = None
        self._applied_fingerprint: list[Any] | None = None
        self.collection_state: CollectionWorkerState = {"status": COLLECTION_STARTING}
        self.last_commit_at: str | None = None
        self.dropped = 0

        self.ownership: WorkerOwnership | None = None
        self.task: asyncio.Task[None] | None = None
        self.effects = asyncio.Lock()
        self.reconnects: set[asyncio.Task[Any]] = set()
        self._shutdown = asyncio.Event()
        self._db_credentials: DbCredentials = {}
        self._credential_versions: dict[tuple[str, str], datetime] = {}
        self._active_definition: SystemCollectionDefinition | None = None
        # Names this database in MQTT session ids; unknown until first applied.
        self._installation: str | None = None

    async def start(self) -> None:
        self._shutdown.clear()
        if self.settings.SYSTEM_COLLECTION_ENABLED:
            self.task = asyncio.create_task(self._run(), name="system-direct-collector")
        else:
            self.collection_state = {"status": COLLECTION_DISABLED}

    async def stop(self) -> None:
        self._shutdown.set()
        if self.task:
            timeout = self.settings.COLLECTION_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS + 2.0
            try:
                await asyncio.wait_for(asyncio.shield(self.task), timeout=timeout)
            except TimeoutError:
                self.task.cancel()
                with suppress(asyncio.CancelledError):
                    await self.task
            except asyncio.CancelledError:
                self.task.cancel()
                with suppress(asyncio.CancelledError):
                    await self.task
                raise
            self.task = None
        await self._stop_workers(clear_buffer=True)
        uncommitted = await self.writer.stop(drain=False)
        self._release_uncommitted_items(uncommitted)

    async def _stop_workers(self, *, clear_buffer: bool = True) -> None:
        with self.guard:
            workers, self.workers = self.workers, []
            self.generation = None
            self.bindings = {}
            self.states = {}
            self.sources = {}
            self.source_workers = {}
            self.attempts = {}
            self.deadlines = {}
            self.retries = {}
            self.failures = {}
            self.quiet = set()
            self.readings = {}
            self.cadences = {}
            if clear_buffer:
                dropped_tokens = self.buffer.pause()
                self._release_stamp_tokens(dropped_tokens)
        await asyncio.gather(
            *(asyncio.to_thread(item.stop) for item in workers),
            return_exceptions=True,
        )

    def _release_stamp_tokens(self, tokens: list[SourceStampToken]) -> None:
        with self.guard:
            for token in tokens:
                waiting = self._waiting_stamps.get(token.reading_id)
                if waiting is not None and waiting.token_id == token.token_id:
                    del self._waiting_stamps[token.reading_id]

    def _release_uncommitted_items(self, items: list[CollectionWriteItem]) -> None:
        tokens = [item.stamp_token for item in items if item.stamp_token is not None]
        self._release_stamp_tokens(tokens)

    def _on_committed(self, items: list[CollectionWriteItem]) -> None:
        """Advance HTTP timestamp_pointer dedup strictly after DB commit."""
        now_iso = datetime.now(UTC).isoformat()
        with self.guard:
            self.last_commit_at = now_iso
            for item in items:
                token = item.stamp_token
                if token is None:
                    continue
                waiting = self._waiting_stamps.get(token.reading_id)
                if waiting is not None and waiting.token_id == token.token_id:
                    del self._waiting_stamps[token.reading_id]
                if token.stamp is None:
                    self._committed_stamps.pop(token.reading_id, None)
                else:
                    self._committed_stamps[token.reading_id] = token.stamp

    def _on_rejected(self, item: CollectionWriteItem) -> None:
        """Clear in-flight stamp token if a row was permanently rejected by DB."""
        if item.stamp_token is not None:
            self._release_stamp_tokens([item.stamp_token])

    async def _apply(
        self, row: SystemCollectionConfiguration, definition: SystemCollectionDefinition
    ) -> None:
        """Switch to a new catalogue, restarting only the sources it changes."""
        selected = definition.streams(selected_only=True)
        self.collection_state = {
            "revision": row.revision,
            "status": COLLECTION_APPLYING,
            "selected_sensors": len(selected),
            "idle": not selected,
        }
        await self._save_status(row.revision, definition)

        previous = self._active_definition if self.generation is not None else None
        kept = _unchanged_sources(previous, definition)
        await self._retire_sources(set(self.sources) - kept)
        unchanged = _unchanged_readings(previous, definition)
        if previous is not None:
            with self.guard:
                dropped = self.buffer.configure(definition, keep=unchanged)
                self._release_stamp_tokens(dropped)

        async with asyncio.timeout(
            self.settings.COLLECTION_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS
        ):
            await self.writer.drain()

        # Clear the latest state of pulled readings whose mapping changed, under
        # the ownership fence, so a remapped reading cannot show a value from an
        # earlier revision. Push readings and unchanged readings keep theirs.
        push_connection_ids = {
            conn.id
            for conn in definition.document.connections
            if conn.protocol == "push"
        }
        keep_state = unchanged | {
            stream.definition.id
            for stream in selected
            if stream.source_id in push_connection_ids
        }
        refs = _referenced_credential_refs(definition)
        async with self._session_factory() as session:
            if self.ownership is not None:
                await self.ownership.fence(session)
            await session.execute(
                delete(CollectionState).where(
                    CollectionState.reading_id.not_in(keep_state)
                )
                if keep_state
                else delete(CollectionState)
            )
            self._credential_versions = await _load_credential_versions(session, refs)
            self._db_credentials = await load_db_credentials(
                session, refs=refs, settings=self.settings
            )
            if self._installation is None:
                self._installation = await _installation_key(session)
            await session.commit()

        self._active_definition = definition
        self._configure_sources(definition, kept=kept)
        self.revision = row.revision
        self._applied_fingerprint = runtime_fingerprint(definition)
        self.collection_state = {
            "revision": row.revision,
            "status": COLLECTION_APPLIED,
            "selected_sensors": len(selected),
            "idle": not selected,
        }

    async def _retire_sources(self, connection_ids: set[str]) -> None:
        """Stop and forget sources the next catalogue changes or drops."""
        with self.guard:
            workers = [
                worker
                for connection_id in connection_ids
                if (worker := self._detach(connection_id)) is not None
            ]
            for connection_id in connection_ids:
                for registry in (self.sources, self.states, self.retries):
                    registry.pop(connection_id, None)
                self.failures.pop(connection_id, None)
        await asyncio.gather(
            *(asyncio.to_thread(worker.stop) for worker in workers),
            return_exceptions=True,
        )

    def _configure_sources(
        self,
        definition: SystemCollectionDefinition,
        *,
        kept: frozenset[str] = frozenset(),
    ) -> None:
        """Bind the catalogue's readings and start every source not ``kept``.

        The first configuration also loads the buffer; later ones find it
        already switched by ``_apply``.
        """
        with self.guard:
            if self.generation is None:
                dropped = self.buffer.configure(definition)
                self._release_stamp_tokens(dropped)
            self.generation = definition.generation
            selected = definition.streams(selected_only=True)
            self.bindings = {}
            for stream in selected:
                self.bindings.setdefault(stream.source_id, {}).setdefault(
                    stream.definition.topic, []
                ).append(stream)
            reading_ids = {stream.definition.id for stream in selected}
            self.readings = {
                key: value for key, value in self.readings.items() if key in reading_ids
            }
            self.cadences = {
                key: value for key, value in self.cadences.items() if key in reading_ids
            }
            self._received_at_us = {
                key: timestamp
                for key, timestamp in self._received_at_us.items()
                if key[1] in self.bindings.get(key[0], {})
            }
            stamped = {
                stream.definition.id
                for stream in selected
                if stream.definition.timestamp_pointer is not None
            }
            self._committed_stamps = {
                key: stamp
                for key, stamp in self._committed_stamps.items()
                if key in stamped
            }
            self._waiting_stamps = {
                key: token
                for key, token in self._waiting_stamps.items()
                if key in stamped
            }
            for connection in definition.document.connections:
                if connection.protocol == "push":
                    continue
                topics = self.bindings.get(connection.id)
                if not topics:
                    continue
                if connection.id in kept:
                    self.sources[connection.id] = (connection, topics)
                else:
                    self._connect(connection, topics)

    def _connect(self, connection, topics, *, quiet: bool = False) -> None:
        """Start one external source client; quiet retries keep prior failure text."""
        source = peer(connection).capitalize()
        access = self.access_resolver(connection) if self.access_resolver else None
        self.sources[connection.id] = (connection, topics)
        if quiet and connection.id in self.states:
            self.quiet.add(connection.id)
            state = self.states[connection.id]
        else:
            state = {"state": "connecting", "message": None}
            self.states[connection.id] = state
        resolved = resolve_broker(
            self.settings,
            connection,
            access,
            db_credentials=self._db_credentials,
        )
        if resolved == "host_not_allowed":
            state.update(
                state="blocked",
                message=f"{source} access is not configured by the operator.",
            )
            return
        if resolved == "credential_missing":
            state.update(
                state="blocked",
                message=f"{source} credentials are not configured by the operator.",
            )
            return
        connection = resolved.connection
        attempt = object()

        def receive(topic, payload, retained):
            self._receive(connection.id, topic, payload, retained, attempt)

        def report(phase, message):
            self._state(connection.id, phase, message, attempt)

        try:
            if isinstance(resolved, ResolvedHttpSource):
                worker = HttpPollWorker(
                    connection,
                    self._poll_intervals(topics),
                    resolved.credential,
                    receive,
                    report,
                    proxy=resolved.proxy,
                )
            else:
                worker = LiveMqttWorker(
                    connection,
                    list(topics),
                    resolved.credential,
                    receive,
                    report,
                    proxy=resolved.proxy,
                    session_id=mqtt_session_id(self._installation, connection.id)
                    if self._installation is not None and _keeps_session(topics)
                    else None,
                    on_gap=lambda: self._gap(connection.id, attempt),
                )
            self.workers.append(worker)
            self.source_workers[connection.id] = worker
            self.attempts[connection.id] = attempt
            self.deadlines[connection.id] = (
                self.clock() + self.settings.SYSTEM_COLLECTION_CONNECT_TIMEOUT_SECONDS
            )
            worker.start()
        except Exception:
            self.quiet.discard(connection.id)
            self.deadlines.pop(connection.id, None)
            state.update(
                state="error",
                message=f"{source} connection could not be initialized.",
            )

    def _gap(self, connection_id, attempt: object) -> None:
        """Count messages a broker sent while its client was away as lost."""
        with self.guard:
            if self.attempts.get(connection_id, REFUSED) is attempt:
                self.buffer.record_gap(datetime.now(UTC), "session_gaps")

    def _poll_intervals(self, topics: dict[str, list[Any]]) -> dict[str, int]:
        fallback = CollectionPolicy().interval_seconds
        return {
            address: max(
                self.settings.SYSTEM_HTTP_MIN_POLL_SECONDS,
                min(stream.policy.cadence or fallback for stream in streams),
            )
            for address, streams in topics.items()
        }

    def _state(self, connection_id, phase, message, attempt: object) -> None:
        with self.guard:
            if self.attempts.get(connection_id, REFUSED) is not attempt:
                return
            if phase == "connected":
                self.deadlines.pop(connection_id, None)
                self.failures.pop(connection_id, None)
                self.quiet.discard(connection_id)
            elif phase in {"connecting", "reconnecting"}:
                self.deadlines.setdefault(
                    connection_id,
                    self.clock()
                    + self.settings.SYSTEM_COLLECTION_CONNECT_TIMEOUT_SECONDS,
                )
                if connection_id in self.quiet:
                    return
            else:
                self.deadlines[connection_id] = REFUSED
                self.quiet.discard(connection_id)
            self.states[connection_id].update(state=phase, message=message)

    def _detach(self, connection_id: str):
        worker = self.source_workers.pop(connection_id, None)
        self.attempts.pop(connection_id, None)
        self.deadlines.pop(connection_id, None)
        self.quiet.discard(connection_id)
        if worker is not None:
            self.workers.remove(worker)
        return worker

    async def _supervise(self) -> None:
        """Retire sources past their outage deadline; start due backoff retries."""
        now = self.clock()
        timeout = self.settings.SYSTEM_COLLECTION_CONNECT_TIMEOUT_SECONDS
        retired = []
        with self.guard:
            for connection_id, deadline in list(self.deadlines.items()):
                if now < deadline:
                    continue
                refused = deadline == REFUSED
                worker = self._detach(connection_id)
                if worker is not None:
                    retired.append(worker)
                failures = self.failures.get(connection_id, 0) + 1
                self.failures[connection_id] = failures
                self.retries[connection_id] = now + min(
                    self.settings.SYSTEM_COLLECTION_RETRY_SECONDS
                    * 2 ** min(failures - 1, 16),
                    self.settings.SYSTEM_COLLECTION_RETRY_MAX_SECONDS,
                )
                state = self.states[connection_id]
                source = peer(self.sources[connection_id][0])
                if refused:
                    fallback = f"The {source} refused the connection."
                    message = f"{state['message'] or fallback} {RETRY_HINT}"
                else:
                    message = (
                        f"Could not reach the {source} within {timeout} seconds, "
                        f"so recording from it is paused. {RETRY_HINT}"
                    )
                state.update(state="error", message=message)
            for connection_id, due in list(self.retries.items()):
                if now >= due and connection_id in self.sources:
                    del self.retries[connection_id]
                    connection, topics = self.sources[connection_id]
                    self._connect(connection, topics, quiet=True)
        await asyncio.gather(
            *(asyncio.to_thread(item.stop) for item in retired),
            return_exceptions=True,
        )

    async def reconnect(self, connection_id: str) -> bool:
        """Replace a recorded source's client now, resetting its backoff.

        Its stored login is current: the poll reloads changed logins within
        two seconds and reconnects the sources that use them.
        """
        return bool(await self._replace_sources({connection_id}))

    async def _replace_sources(self, connection_ids: set[str]) -> list[str]:
        """Start fresh clients for recorded sources, resetting their backoff.

        A persistent MQTT session allows one client at a time, so the old
        clients leave before the new ones connect.
        """
        with self.guard:
            if self.generation is None:
                return []
            workers = [
                worker
                for connection_id in connection_ids
                if (worker := self._detach(connection_id)) is not None
            ]
        await asyncio.gather(
            *(asyncio.to_thread(worker.stop) for worker in workers),
            return_exceptions=True,
        )
        replaced = []
        with self.guard:
            if self.generation is None:
                return []
            for connection_id in sorted(connection_ids):
                source = self.sources.get(connection_id)
                if source is None:
                    continue
                self.retries.pop(connection_id, None)
                self.failures.pop(connection_id, None)
                self._connect(*source)
                replaced.append(connection_id)
        return replaced

    async def _refresh_credentials_locked(self) -> list[str]:
        """Reload referenced stored logins and reconnect only affected sources."""
        definition = self._active_definition
        if definition is None or self.generation is None:
            return []
        refs = _referenced_credential_refs(definition)
        if not refs:
            self._credential_versions = {}
            return []
        async with self._session_factory() as session:
            if self.ownership is not None:
                await self.ownership.fence(session)
            new_versions = await _load_credential_versions(session, refs)
            new_creds = await load_db_credentials(
                session, refs=refs, settings=self.settings
            )
        changed_refs = {
            ref
            for ref in refs
            if not _credential_equal(self._db_credentials.get(ref), new_creds.get(ref))
        }
        self._credential_versions = new_versions
        self._db_credentials = new_creds
        if not changed_refs:
            return []

        with self.guard:
            affected = {
                connection_id
                for connection_id, (connection, _) in self.sources.items()
                if (connection.protocol, connection.credential_ref) in changed_refs
            }
        return await self._replace_sources(affected)

    def _admit_stream(
        self,
        stream: Any,
        payload: bytes,
        received_at: datetime,
        received_at_seconds: float,
        retained: bool,
        stamps: dict[str, str | int | float | None],
        event_times: dict[str, datetime],
    ) -> None:
        reading_id = stream.definition.id
        token: SourceStampToken | None = None
        if reading_id in stamps:
            self._next_token_id += 1
            token = SourceStampToken(
                reading_id=reading_id,
                stamp=stamps[reading_id],
                token_id=self._next_token_id,
            )
        accepted = self.buffer.receive(
            reading_id,
            payload,
            received_at,
            retained=retained,
            stamp_token=token,
            event_time=event_times.get(reading_id, received_at),
        )
        if not accepted:
            self.dropped += 1
            return
        if token is not None:
            self._waiting_stamps[reading_id] = token
        if not retained:
            self._record_arrival(reading_id, received_at_seconds)

    def _receive(
        self,
        connection_id: str,
        topic: str,
        payload: bytes,
        retained: bool,
        attempt: object,
    ) -> None:
        with self.guard:
            if self.attempts.get(connection_id, REFUSED) is not attempt:
                return
            if len(payload) > MAX_PAYLOAD_BYTES:
                self.dropped += 1
                return
            streams = self.bindings.get(connection_id, {}).get(topic, [])
            if not streams:
                return
            try:
                decoded = payload.decode("utf-8")
            except UnicodeError:
                self.dropped += 1
                return

            key = (connection_id, topic)
            # PostgreSQL stores microseconds. Preserve separate arrivals even
            # when a network-thread burst shares one clock tick; all readings
            # from the same upstream message share one receipt timestamp.
            received_at_us = max(
                time.time_ns() // 1000, self._received_at_us.get(key, 0) + 1
            )
            self._received_at_us[key] = received_at_us
            received_at_seconds = received_at_us / 1_000_000
            received_at = datetime.fromtimestamp(received_at_seconds, UTC)

            source = self.sources.get(connection_id)
            is_http = source is not None and source[0].protocol == "http"
            unchanged, stamps, event_times = self._source_stamps(
                decoded, streams, deduplicate=is_http
            )
            if len(unchanged) == len(streams):
                return

            for stream in streams:
                if stream.definition.id not in unchanged:
                    self._admit_stream(
                        stream,
                        payload,
                        received_at,
                        received_at_seconds,
                        retained,
                        stamps,
                        event_times,
                    )

    def _source_stamps(
        self, decoded: str, streams: list[Any], *, deduplicate: bool = True
    ) -> tuple[
        frozenset[str],
        dict[str, str | int | float | None],
        dict[str, datetime],
    ]:
        """Resolve timestamp_pointer into event_time and HTTP dedup tokens."""
        stamped = [
            stream
            for stream in streams
            if stream.definition.timestamp_pointer is not None
        ]
        if not stamped:
            return frozenset(), {}, {}
        try:
            document = json.loads(decoded)
        except (ValueError, RecursionError):
            return frozenset(), {}, {}
        unchanged: set[str] = set()
        stamps: dict[str, str | int | float | None] = {}
        event_times: dict[str, datetime] = {}
        for stream in stamped:
            identity = stream.definition.id
            try:
                stamp = resolve_pointer(document, stream.definition.timestamp_pointer)
            except (KeyError, IndexError, TypeError, ValueError):
                stamp = None
            if isinstance(stamp, bool) or not isinstance(stamp, (str, int, float)):
                stamp = None
            if deduplicate:
                waiting = self._waiting_stamps.get(identity)
                last = (
                    self._committed_stamps.get(identity)
                    if waiting is None
                    else waiting.stamp
                )
                if stamp is not None and stamp == last:
                    unchanged.add(identity)
                    continue
                stamps[identity] = stamp
            if stamp is not None:
                try:
                    event_times[identity] = parse_event_timestamp(stamp)
                except (ValueError, OverflowError, OSError):
                    self.buffer.counters["invalid_event_timestamp"] += 1
        return frozenset(unchanged), stamps, event_times

    def _record_arrival(self, reading_id: str, received_at_seconds: float) -> None:
        cadence = self.cadences.get(reading_id)
        if cadence is None:
            cadence = ArrivalCadence()
            self.cadences[reading_id] = cadence
        cadence.add(received_at_seconds)
        self.readings[reading_id] = {
            "fresh_received_at": datetime.fromtimestamp(
                received_at_seconds, UTC
            ).isoformat(),
            "typical_interval_seconds": cadence.typical_seconds,
        }

    async def _emit_once(self) -> int:
        """Move due observations into TelemetryWriter when pending capacity exists."""
        space = self.writer.available_capacity
        if space <= 0:
            with suppress(TimeoutError):
                async with asyncio.timeout(0.05):
                    space = await self.writer.wait_for_capacity()
        if space <= 0:
            return 0
        observations = self.buffer.take(limit=min(500, space))
        if not observations:
            return 0
        items = [obs.to_write_item() for obs in observations]
        await self.writer.write_items(items)
        return len(items)

    async def _emit_forever(self) -> None:
        while not self._shutdown.is_set():
            emitted = await self._emit_once()
            if emitted == 0:
                await asyncio.sleep(0.02)

    async def _drain_buffer_to_writer(self, deadline: float) -> None:
        """Flush buffered observations into TelemetryWriter before stopping it."""
        while time.monotonic() < deadline:
            if self.writer.fatal_error is not None:
                return
            emitted = await self._emit_once()
            if emitted == 0 and self.buffer.metrics()["original_queue"] == 0:
                return
            if emitted == 0:
                await asyncio.sleep(0.02)

    async def _sleep_or_shutdown(self, seconds: float) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._shutdown.wait(), timeout=seconds)

    async def _run(self) -> None:
        while not self._shutdown.is_set():
            try:
                await self._run_owned()
            except asyncio.CancelledError:
                raise
            except Exception:
                await self._stop_workers()
                logger.exception("System collector interrupted; retrying")
            if not self._shutdown.is_set():
                await self._sleep_or_shutdown(5.0)

    async def _run_owned(self) -> None:
        async with get_async_engine().connect() as ownership:
            lease = await WorkerOwnership.acquire(ownership, SYSTEM_INGRESS_LOCK)
            if lease is None:
                return
            self.ownership = self.writer.ownership = lease
            stop_listening = await self._listen_for_reconnects(ownership)
            completed = False
            try:
                await self.writer.start()
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(self._emit_forever(), name="collector-emit")
                    tasks.create_task(
                        self._poll_owned(ownership), name="collector-poll"
                    )
                completed = True
            finally:
                with suppress(Exception):
                    await stop_listening()
                if completed and self.writer.fatal_error is None:
                    deadline = (
                        time.monotonic()
                        + self.settings.COLLECTION_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS
                    )
                    await self._stop_workers(clear_buffer=False)
                    try:
                        await self._drain_buffer_to_writer(deadline)
                    except Exception:
                        logger.exception(
                            "Could not hand buffered readings to the writer "
                            "before shutdown"
                        )
                    uncommitted = await self.writer.stop(
                        drain=self.writer.fatal_error is None
                    )
                    with self.guard:
                        dropped_tokens = self.buffer.pause()
                        self._release_stamp_tokens(dropped_tokens)
                    self._release_uncommitted_items(uncommitted)
                else:
                    await self._stop_workers(clear_buffer=True)
                    uncommitted = await self.writer.stop(drain=False)
                    self._release_uncommitted_items(uncommitted)
                self.ownership = self.writer.ownership = None
                with suppress(Exception):
                    await lease.release(ownership)

    async def _listen_for_reconnects(self, ownership):
        driver = (await ownership.get_raw_connection()).driver_connection
        loop = asyncio.get_running_loop()

        def requested(_connection, _pid, _channel, connection_id):
            task = loop.create_task(self.reconnect(connection_id))
            self.reconnects.add(task)
            task.add_done_callback(self.reconnects.discard)

        await driver.add_listener(RECONNECT_CHANNEL, requested)

        async def stop_listening():
            await driver.remove_listener(RECONNECT_CHANNEL, requested)

        return stop_listening

    def _build_status_documents(
        self, revision: int | None, definition: SystemCollectionDefinition | None
    ) -> tuple[CollectionWorkerState, IngressWorkerState]:
        now_iso = datetime.now(UTC).isoformat()
        collection: CollectionWorkerState = {
            **self.collection_state,
            "checked_at": now_iso,
            "counters": self.buffer.metrics(),
            "records_written": self.writer.total_records_written,
            "records_deduplicated": self.writer.total_records_deduplicated,
            "records_shifted": self.writer.total_records_shifted,
            "diagnostics": self.diagnostics.snapshot(),
        }
        with self.guard:
            sources = {key: dict(value) for key, value in self.states.items()}
            readings = {key: dict(value) for key, value in self.readings.items()}
            ingress_status = self._ingress_status(definition)
            ingress: IngressWorkerState = {
                "revision": revision or 0,
                "generation": self.generation,
                "status": ingress_status,
                "sources": sources,
                "readings": readings,
                "checked_at": now_iso,
                "last_publish_at": self.last_commit_at,
                "dropped": self.dropped,
            }
        return collection, ingress

    def _ingress_status(self, definition: SystemCollectionDefinition | None) -> str:
        if definition is None:
            return INGRESS_CONNECTING
        configured = self.generation == definition.generation or not any(
            True for _ in definition.streams(selected_only=True)
        )
        return INGRESS_APPLIED if configured else INGRESS_CONNECTING

    async def _save_status(
        self, revision: int | None, definition: SystemCollectionDefinition | None
    ) -> None:
        collection, ingress = self._build_status_documents(revision, definition)
        async with self._session_factory() as session:
            if self.ownership is not None:
                await self.ownership.fence(session)
            await session.execute(
                update(SystemCollectionConfiguration)
                .where(
                    SystemCollectionConfiguration.id == 1,
                    SystemCollectionConfiguration.revision == revision,
                )
                .values(collection_status=collection, ingress_status=ingress)
            )
            await session.commit()

    async def _reconcile_row(
        self, row: SystemCollectionConfiguration
    ) -> SystemCollectionDefinition:
        definition = SystemCollectionDefinition.model_validate(row.document)
        fingerprint = runtime_fingerprint(definition)
        if (
            self.revision >= 0
            and self.revision != row.revision
            and self._applied_fingerprint == fingerprint
        ):
            # Label/cosmetic changes do not alter streams, topics or sampling.
            self._active_definition = definition
            self.revision = row.revision
            self.collection_state["revision"] = row.revision
            return definition
        if self.revision != row.revision or self.generation != definition.generation:
            await self._apply(row, definition)
        return definition

    async def _poll_owned(self, ownership) -> None:
        lease = self.ownership
        if lease is None:
            raise RuntimeError("Collector has no ownership lease")
        while not self._shutdown.is_set():
            await ownership.execute(text("SELECT 1"))
            await ownership.commit()
            if self.writer.fatal_error is not None:
                raise self.writer.fatal_error
            async with self.effects:
                refs = _referenced_credential_refs(self._active_definition)
                versions: dict[tuple[str, str], datetime] | None = None
                async with self._session_factory() as session:
                    await lease.fence(session)
                    row = await session.scalar(
                        select(SystemCollectionConfiguration).where(
                            SystemCollectionConfiguration.id == 1
                        )
                    )
                    if row is not None and refs:
                        versions = await _load_credential_versions(session, refs)
                if row is not None:
                    try:
                        definition = await self._reconcile_row(row)
                        if (
                            versions is not None
                            and versions != self._credential_versions
                        ):
                            await self._refresh_credentials_locked()
                        await self._supervise()
                        await self._save_status(row.revision, definition)
                    except Exception:
                        await self._stop_workers()
                        self.revision = -1
                        self._applied_fingerprint = None
                        self.collection_state = {
                            "revision": row.revision,
                            "status": COLLECTION_ERROR,
                            "error": (
                                "Collection could not be applied or written; retrying"
                            ),
                        }
                        with suppress(Exception):
                            await self._save_status(row.revision, None)
                        raise
            await self._sleep_or_shutdown(2.0)
