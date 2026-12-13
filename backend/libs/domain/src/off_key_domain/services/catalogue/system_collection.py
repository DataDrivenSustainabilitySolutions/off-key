"""Explicit collection actions and safe runtime reconciliation of catalogue edits."""

from datetime import UTC, datetime
from math import ceil
from uuid import uuid4

from off_key_core.db.collection import lock_collection_configuration
from off_key_core.db.collection_runtime import read_collection_runtime
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import MonitoringService
from off_key_core.db.pipeline_claims import (
    claimed_reading_ids,
    monitor_claim_condition,
    pending_activations,
)
from off_key_core.db.system import SystemCollectionConfiguration, SystemConfiguration
from off_key_core.schemas.collection_policy import CollectionPolicy
from off_key_core.schemas.collection_rules import (
    CollectionRuleEdit,
    CollectionRuleScope,
    SystemCollectionRuleChange,
)
from off_key_core.schemas.system_collection import (
    SystemCollectionDefinition,
    SystemCollectionPreview,
    build_bindings,
    runtime_fingerprint,
)
from off_key_core.utils.collection_rules import CollectionRuleResolver
from sqlalchemy import select

from ...config.system_live import get_system_live_settings
from ...errors import ConflictError, ValidationError
from ..orchestration.collection_monitors import CollectionMonitorService
from .broker_access import BrokerRouteAccess, resolve_broker
from .collection_rule_edits import apply_rule_edits, policy_metadata
from .source_credentials import load_db_credentials


class SystemCollectionService:
    def __init__(self, session):
        self.session = session

    async def current(self, document):
        runtime = await read_collection_runtime(self.session)
        return runtime, self.project(document, runtime.catalog)

    @staticmethod
    def project(document, previous):
        bindings = build_bindings(document, previous.bindings)
        known = {stream.id for stream in document.streams}
        reading_ids = {(stream.connection_id, stream.id) for stream in document.streams}
        brokers = {broker.id for broker in document.connections}
        old_inputs = {
            stream.id: (stream.connection_id, stream.topic)
            for stream in previous.document.streams
        }
        new = {
            stream.id
            for stream in document.streams
            if old_inputs.get(stream.id) != (stream.connection_id, stream.topic)
        }
        clock = previous.registration_clock + bool(new)
        proposed = SystemCollectionDefinition(
            document=document.model_copy(deep=True),
            bindings=bindings,
            generation=previous.generation,
            rules_version=1,
            # Admissions acknowledge an input; explicit policies follow stable IDs.
            rules=[
                rule
                for rule in previous.rules
                if rule.scope.connection_id in brokers
                and (
                    rule.scope.kind != "reading"
                    or (
                        (rule.scope.connection_id, rule.scope.reading_id) in reading_ids
                        and (
                            rule.policy is not None or rule.scope.reading_id not in new
                        )
                    )
                )
            ],
            registration_clock=clock,
            registered_at={
                key: clock if key in new else previous.registered_at[key]
                for key in known
            },
        )
        proposed.document.default_policy = CollectionPolicy()
        CollectionRuleResolver(proposed).materialize()
        return proposed

    async def prepare(self, document, catalogue_revision, runtime, change):
        revision = runtime.revision
        if (
            catalogue_revision != change.expected_revision
            or revision != change.expected_collection_revision
        ):
            raise ConflictError(
                "The catalogue or collection changed. "
                "Reload before applying this change."
            )
        proposed = self.project(document, runtime.catalog)
        if isinstance(change, SystemCollectionRuleChange):
            apply_rule_edits(proposed, change.rule_changes)
        else:
            selected = set(change.stream_ids)
            known = {stream.id for stream in proposed.document.streams}
            if not selected <= known:
                raise ValidationError("Select existing catalogue readings.")
            apply_rule_edits(
                proposed,
                [
                    CollectionRuleEdit(
                        scope=CollectionRuleScope(
                            kind="reading",
                            connection_id=stream.connection_id,
                            reading_id=stream.id,
                        ),
                        policy=change.policy,
                    )
                    for stream in proposed.document.streams
                    if stream.id in selected
                ],
            )
        streams = proposed.streams(selected_only=True)
        previous_inputs = {
            item.accepted_topic: item.signature
            for item in runtime.catalog.streams(selected_only=True)
        }
        if any(
            previous_inputs.get(item.accepted_topic) != item.signature
            for item in streams
        ):
            await self._validate_access_with_db(proposed)
        affected = await self.affected(runtime.catalog, proposed)
        persisted = list(streams)
        before = {
            stream.id: stream.policy or runtime.catalog.document.default_policy
            for stream in runtime.catalog.document.streams
        }
        resolver = CollectionRuleResolver(proposed)
        starts = stops = rates = 0
        preview_bindings = {}
        connections = (
            {edit.scope.connection_id for edit in change.rule_changes}
            if isinstance(change, SystemCollectionRuleChange)
            else None
        )
        for stream in proposed.document.streams:
            old = before.get(stream.id, CollectionPolicy())
            policy, origin = resolver.resolve(stream)
            starts += old.mode == "off" and policy.mode != "off"
            stops += old.mode != "off" and policy.mode == "off"
            rates += old.mode != "off" and policy.mode != "off" and old != policy
            if connections is None or stream.connection_id in connections:
                preview_bindings[stream.id] = {
                    "policy": policy.model_dump(mode="json"),
                    "policy_origin": origin,
                }
        preview = SystemCollectionPreview(
            revision=catalogue_revision,
            collection_revision=revision,
            selected_readings=len(streams),
            sampled_rows_per_day_ceiling=sum(
                ceil(86400 / item.policy.interval_seconds)
                for item in persisted
                if item.policy.mode == "sample"
            ),
            original_rate_readings=sum(
                item.policy.mode == "original" for item in persisted
            ),
            affected_monitors=affected,
            changed_readings=starts + stops + rates,
            starting_readings=starts,
            stopping_readings=stops,
            rate_changed_readings=rates,
            bindings=preview_bindings,
            rules=proposed.rules,
        )
        return proposed, preview

    async def _validate_access_with_db(self, definition) -> None:
        selected = {item.source_id for item in definition.streams(selected_only=True)}
        if not selected:
            return
        refs = {
            (connection.protocol, connection.credential_ref)
            for connection in definition.document.connections
            if connection.id in selected
            and connection.protocol != "push"
            and connection.credential_ref
        }
        settings = get_system_live_settings()
        db_credentials = await load_db_credentials(
            self.session, refs=refs, settings=settings
        )
        self._validate_access(definition, db_credentials=db_credentials)

    @staticmethod
    def _validate_access(definition, *, db_credentials=None) -> None:
        selected = {item.source_id for item in definition.streams(selected_only=True)}
        if not selected:
            return
        settings = get_system_live_settings()
        if not settings.SYSTEM_COLLECTION_ENABLED:
            raise ValidationError("Collection is disabled by the operator.")
        pull_connections = [
            connection
            for connection in definition.document.connections
            if connection.id in selected and connection.protocol != "push"
        ]
        if not pull_connections:
            return
        access = BrokerRouteAccess(settings)
        for connection in pull_connections:
            resolved = resolve_broker(
                settings,
                connection,
                access(connection),
                db_credentials=db_credentials,
            )
            polled = connection.protocol == "http"
            if resolved == "host_not_allowed":
                raise ValidationError(
                    "A selected HTTP source is outside the operator's HTTP "
                    "origin allowlist."
                    if polled
                    else "A selected broker is outside the operator's broker allowlist."
                )
            if resolved == "credential_missing":
                source = "HTTP source" if polled else "broker"
                raise ValidationError(
                    f"A selected {source}'s credential reference "
                    "is not configured by the operator."
                )

    @staticmethod
    def _changed_inputs(before, after) -> tuple[set[str], set[str]]:
        def topic_signatures(catalog):
            return {
                item.accepted_topic: item.signature
                for item in catalog.streams(selected_only=True)
            }

        def reading_signatures(catalog):
            return {
                item.definition.id: item.signature
                for item in catalog.streams(selected_only=True)
            }

        old_topics, new_topics = topic_signatures(before), topic_signatures(after)
        changed_topics = {
            key
            for key in old_topics.keys() | new_topics.keys()
            if old_topics.get(key) != new_topics.get(key)
        }
        old_readings, new_readings = (
            reading_signatures(before),
            reading_signatures(after),
        )
        changed_readings = {
            key
            for key in old_readings.keys() | new_readings.keys()
            if old_readings.get(key) != new_readings.get(key)
        }
        return changed_topics, changed_readings

    async def affected(self, before, after):
        changed_topics, changed_readings = self._changed_inputs(before, after)
        if not changed_topics and not changed_readings:
            return []

        def _matches(record, fallback_topics) -> bool:
            bound = claimed_reading_ids(record)
            if bound:
                return bool(changed_readings.intersection(bound))
            return bool(changed_topics.intersection(fallback_topics or []))

        if any(
            _matches(item, item.claim_topics)
            for item in await pending_activations(self.session)
        ):
            raise ConflictError(
                "A pending pipeline activation reserves these inputs. "
                "Finish or cancel it before changing their collection."
            )
        monitors = await self.session.scalars(
            select(MonitoringService).where(monitor_claim_condition())
        )
        return [
            {"id": item.id, "name": item.container_name}
            for item in monitors
            if _matches(item, item.mqtt_topic)
        ]

    async def sync_structure(self, document, *, actor, pause_monitors=False):
        runtime, proposed = await self.current(document)
        if runtime_fingerprint(runtime.catalog) != runtime_fingerprint(proposed):
            await self._validate_access_with_db(proposed)
        affected = await self.affected(runtime.catalog, proposed)
        await self.protect_monitors(affected, pause_monitors, proposed)
        await self.persist(proposed, actor=actor)
        return proposed.document

    async def protect_monitors(self, affected, pause, proposed):
        if affected and not pause:
            raise ConflictError(
                "This change affects running monitors. "
                "Pause them in Services before changing their inputs."
            )
        if not affected:
            return
        before = await self._revision_guard()
        await CollectionMonitorService(self.session).pause_monitors(affected)
        await lock_collection_configuration(self.session)
        await require_application_writes(self.session)
        if await self._revision_guard() != before:
            raise ConflictError(
                "The catalogue or collection changed while monitors stopped. "
                "Reload before applying this change."
            )
        runtime = await read_collection_runtime(self.session)
        stopped_ids = {item["id"] for item in affected}
        current = await self.affected(runtime.catalog, proposed)
        if any(item["id"] not in stopped_ids for item in current):
            raise ConflictError(
                "A new monitor started while inputs were changing. "
                "Reload before applying this change."
            )

    async def _revision_guard(self):
        system = await self.session.scalar(
            select(SystemConfiguration.revision).where(SystemConfiguration.id == 1)
        )
        collection = await self.session.scalar(
            select(SystemCollectionConfiguration.revision).where(
                SystemCollectionConfiguration.id == 1
            )
        )
        return system or 0, collection or 0

    async def persist(self, definition, *, actor):
        row = await self.session.scalar(
            select(SystemCollectionConfiguration).where(
                SystemCollectionConfiguration.id == 1
            )
        )
        previous = (
            SystemCollectionDefinition.model_validate(row.document) if row else None
        )
        changed = previous is None or runtime_fingerprint(
            previous
        ) != runtime_fingerprint(definition)
        if changed:
            definition.generation = uuid4().hex
        if row is None:
            row = SystemCollectionConfiguration(id=1, revision=0)
            self.session.add(row)
        row.document = definition.model_dump(mode="json")
        row.updated_by = actor
        row.updated_at = datetime.now(UTC)
        # changed already covers a first save (previous is None).
        if changed or policy_metadata(previous) != policy_metadata(definition):
            row.revision += 1
            row.ingress_status = {}
            row.collection_status = {}
        await self.session.flush()
