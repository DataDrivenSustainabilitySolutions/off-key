"""Durable, retryable replacement with source claims surviving remote uncertainty."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from off_key_core.config.logs import logger
from off_key_core.db.collection import lock_collection_configuration
from off_key_core.db.collection_runtime import (
    monitoring_collection_fingerprint,
    read_collection_runtime,
)
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Agent,
    MemberFavorite,
    MonitoringPipeline,
    MonitoringService,
    PipelineActivation,
    PipelineProposal,
    PipelineRevision,
    PipelineRun,
    SystemConfiguration,
    User,
)
from off_key_core.db.pipeline_claims import (
    TERMINAL_ACTIVATION_PHASES,
    claim_owners,
    claimed_reading_ids,
    first_overlap,
    first_reading_overlap,
    monitor_claim_condition,
    pending_activations,
)
from off_key_core.db.run_events import run_event
from off_key_core.models.pipelines import (
    compile_pipeline,
    derive_monitoring_config,
    execution_fingerprint,
    pipeline_catalog_id,
    validate_pipeline,
)
from off_key_core.schemas.collection_status import is_applied
from off_key_core.schemas.pipelines import (
    BoundInput,
    MonitorRationale,
    PipelineActivationRequest,
    PipelineActivationView,
    PipelineApplyRequest,
    PipelineBindingMetadata,
    PipelineDefinition,
    PipelineExecutionConfig,
    PipelineReadingMetadata,
)
from off_key_core.schemas.radar import (
    PerformanceConfig,
    RadarOperationalStatus,
    RadarStartConfig,
)
from off_key_core.utils.json_budget import bounded_utf8_text
from off_key_core.utils.mqtt_topics import (
    derive_monitoring_sensor_keys,
)
from sqlalchemy import delete, literal, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ...config.config import get_tactic_settings
from ...errors import ConflictError, NotFoundError, ValidationError
from ..orchestration.radar import RadarOrchestrationService
from ..orchestration.radar_status import (
    PIPELINE_ACTIVATION_HEARTBEAT_MAX_AGE_SECONDS,
    heartbeat_age_seconds,
)
from ..orchestration.radar_workloads import RadarWorkloadManager
from . import activation_transitions as transitions
from .history import record
from .library import require_authoring
from .preflight import PipelinePreflight, PreflightRejected
from .proposals import require_tested
from .runs import service_run

FORM_DESCRIPTION = "Created by the monitoring setup form"


def activation_view(row):
    return PipelineActivationView.model_validate(
        {
            key: getattr(row, key)
            for key in PipelineActivationView.model_fields
            if key != "issues"
        }
        | {"issues": (row.preflight or {}).get("issues", [])}
    )


RETIRED_PREDECESSOR = (
    "The monitor being replaced has already stopped, so cancelling now would leave "
    "nothing running. Let the replacement finish starting, then stop it if needed."
)


async def carry_monitor_favorites(session, previous_id, next_id):
    """Members who starred the replaced monitor keep the star on its successor."""
    starred = select(
        MemberFavorite.user_id,
        literal("monitor"),
        literal(next_id),
        MemberFavorite.created_at,
    ).where(MemberFavorite.kind == "monitor", MemberFavorite.item_id == previous_id)
    await session.execute(
        pg_insert(MemberFavorite)
        .from_select(["user_id", "kind", "item_id", "created_at"], starred)
        .on_conflict_do_nothing()
    )
    await session.execute(
        delete(MemberFavorite).where(
            MemberFavorite.kind == "monitor", MemberFavorite.item_id == previous_id
        )
    )


class ActivationOwnershipLost(RuntimeError):
    """A delayed controller must leave the newer durable activation untouched."""


def _named(launch_config, service_id: str) -> str:
    """A monitor as a refusal names it: by its name and id."""
    name = (launch_config or {}).get("display_name")
    return f"Monitor '{name}' ({service_id})" if name else f"Monitor {service_id}"


class PipelineActivations:
    def __init__(self, session, workloads=None):
        self.session = session
        self._workloads = workloads

    @property
    def workloads(self):
        if self._workloads is None:
            self._workloads = RadarWorkloadManager()
        return self._workloads

    def _orchestration(self):
        return RadarOrchestrationService(self.session, workloads=self.workloads)

    async def get(self, identifier):
        return activation_view(await self._row(identifier))

    async def _row(self, identifier, *, lock=False):
        row = await self.session.get(
            PipelineActivation, identifier, with_for_update=lock, populate_existing=True
        )
        if row is None:
            raise NotFoundError("Pipeline activation not found")
        return row

    async def _owned_row(self, identifier, token, phase):
        # Keep the same lock order as submit/advance/cancel. Remote calls commit
        # before waiting; every resumed transition must reclaim this fence.
        await lock_collection_configuration(self.session)
        await require_application_writes(self.session)
        row = await self._row(identifier, lock=True)
        if (
            row.controller_token != token
            or row.phase != phase
            or row.lease_expires_at is None
            or row.lease_expires_at <= datetime.now(UTC)
        ):
            raise ActivationOwnershipLost("Pipeline controller lease was superseded")
        return row

    async def submit(self, request: PipelineActivationRequest):
        return await self._submit(request)

    async def apply(
        self, request: PipelineApplyRequest, caller: User | Agent | None = None
    ):
        """Atomically snapshot, bind and reserve a directly configured service.

        ``caller`` goes into the monitor's history with the request's
        rationale and test, so members can see who started it and why.
        """
        return await self._submit(request, caller=caller)

    async def apply_form(
        self, request: PipelineApplyRequest, performance: PerformanceConfig
    ):
        """Run a setup-form monitor as a pipeline, also while the workbench is off."""
        return await self._submit(request, performance=performance, workbench=False)

    async def _submit(
        self,
        request: PipelineActivationRequest | PipelineApplyRequest,
        *,
        performance: PerformanceConfig | None = None,
        workbench: bool = True,
        caller: User | Agent | None = None,
    ):
        if workbench:
            require_authoring()
        await lock_collection_configuration(self.session)
        await require_application_writes(self.session)
        request_hash = hashlib.sha256(
            json.dumps(
                request.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
        existing = await self.session.scalar(
            select(PipelineActivation).where(
                PipelineActivation.idempotency_key == request.idempotency_key
            )
        )
        if existing is not None:
            if existing.request_hash != request_hash:
                raise ConflictError(
                    "Idempotency key already identifies a different activation"
                )
            return activation_view(existing)
        rationale, test_run_id, proposal = await self._reasons(request)
        revision, design, definition = (
            await self._snapshot(
                request,
                description="" if workbench else FORM_DESCRIPTION,
            )
            if isinstance(request, PipelineApplyRequest)
            else await self._published_design(request)
        )
        predecessor = await self._predecessor(request)
        performance, topics, bindings, snapshot = await self._bindings(
            request, definition, performance or PerformanceConfig()
        )
        claims = await self._claims(request, predecessor, bindings, topics)
        now = datetime.now(UTC)
        identifier, service_id, run_id = str(uuid4()), str(uuid4()), str(uuid4())
        execution = PipelineExecutionConfig(
            definition=definition,
            bindings=bindings,
            revision_id=revision.id,
            run_id=run_id,
            fingerprint=execution_fingerprint(definition, bindings),
        )
        system_revision = await self.session.scalar(
            select(SystemConfiguration.revision).where(SystemConfiguration.id == 1)
        )
        config = RadarStartConfig(
            container_name=f"pipeline-{service_id}",
            display_name=request.display_name,
            mqtt_topics=topics,
            monitoring=derive_monitoring_config(definition),
            performance_config=performance,
            pipeline=execution,
            shadow=request.shadow,
            silence_after_seconds=self._silence_limits(bindings, snapshot),
            catalogue_revision=system_revision,
            collection_revision=snapshot.revision,
        )
        reading_ids = [binding.reading_id for binding in bindings]
        collection_fingerprint = await monitoring_collection_fingerprint(
            self.session, topics, reading_ids=reading_ids
        )
        predecessor_run = (
            await service_run(self.session, predecessor.id) if predecessor else None
        )
        launch = config.model_dump(mode="json")
        run = PipelineRun(
            id=run_id,
            service_id=service_id,
            revision_id=revision.id,
            predecessor_run_id=predecessor_run.id if predecessor_run else None,
            execution=execution.model_dump(mode="json"),
            launch_config=launch,
            layout=design.layout,
            binding_metadata=(
                await self._binding_metadata(bindings, snapshot, collection_fingerprint)
            ).model_dump(mode="json"),
            status="reserved",
            created_at=now,
        )
        self.session.add(run)
        await self.session.flush()
        row = PipelineActivation(
            id=identifier,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            revision_id=revision.id,
            service_id=service_id,
            run_id=run_id,
            predecessor_service_id=request.replace_service_id,
            predecessor_lifecycle_version=predecessor.lifecycle_version
            if predecessor
            else None,
            retirement_started=False,
            phase="requested",
            claim_topics=claims,
            collection_fingerprint=collection_fingerprint,
            launch_config=launch,
            cancel_requested=False,
            created_at=now,
            updated_at=now,
            phase_entered_at=now,
        )
        self.session.add(row)
        if caller is not None:
            record(
                self.session,
                service_id,
                "started",
                caller,
                rationale=rationale,
                test_run_id=test_run_id,
                shadow=request.shadow,
                proposal=proposal,
            )
        self.session.add(
            run_event(
                run_id,
                "activation_phase",
                stage="requested",
                occurred_at=now,
                detail={
                    "revision_id": revision.id,
                    "replaces_service_id": request.replace_service_id,
                },
            )
        )
        await self.session.commit()
        return activation_view(row)

    async def _reasons(self, request):
        """Why a monitor starts: the rationale, the test behind it and the
        proposal it accepts, checked before anything is reserved."""
        if not isinstance(request, PipelineApplyRequest):
            return None, None, None
        rationale, test_run_id, proposal = request.rationale, None, None
        fingerprint = validate_pipeline(request.definition).fingerprint
        if request.test_run_id:
            test_run_id = request.test_run_id
            await require_tested(self.session, test_run_id, fingerprint)
        if request.proposal_id:
            proposal = await self.session.get(PipelineProposal, request.proposal_id)
            if proposal is None:
                raise NotFoundError("Proposal not found")
            if rationale is None and proposal.rationale:
                rationale = MonitorRationale.model_validate(proposal.rationale)
            if test_run_id is None and proposal.test_run_id:
                # A member may change the design before starting it; the test
                # then speaks for another design and is left out.
                try:
                    await require_tested(
                        self.session, proposal.test_run_id, fingerprint
                    )
                    test_run_id = proposal.test_run_id
                except ValidationError:
                    test_run_id = None
        return rationale, test_run_id, proposal

    async def _snapshot(self, request: PipelineApplyRequest, *, description: str):
        try:
            compiled = compile_pipeline(request.definition)
        except ValueError as exc:
            raise ValidationError(bounded_utf8_text(str(exc), 4096)) from exc
        now = datetime.now(UTC)
        definition = compiled.definition.model_dump(mode="json")
        design = MonitoringPipeline(
            id=str(uuid4()),
            name=request.display_name,
            description=description,
            archived=False,
            is_template=False,
            version=1,
            draft=definition,
            layout=request.layout.model_dump(mode="json"),
            created_at=now,
            updated_at=now,
        )
        self.session.add(design)
        await self.session.flush()
        revision = PipelineRevision(
            id=str(uuid4()),
            pipeline_id=design.id,
            number=1,
            definition=definition,
            fingerprint=compiled.fingerprint,
            catalog_id=pipeline_catalog_id(),
            created_at=now,
        )
        self.session.add(revision)
        await self.session.flush()
        return revision, design, compiled.definition

    async def _published_design(self, request):
        revision = await self.session.get(PipelineRevision, request.revision_id)
        if revision is None:
            raise NotFoundError("Pipeline revision not found")
        design = await self.session.get(MonitoringPipeline, revision.pipeline_id)
        if design.archived:
            raise ConflictError("Restore the archived design before activation")
        try:
            compiled = compile_pipeline(
                PipelineDefinition.model_validate(revision.definition)
            )
        except ValueError as exc:
            raise ConflictError(
                "Published component contracts are no longer supported; "
                "publish a validated revision"
            ) from exc
        if compiled.fingerprint != revision.fingerprint:
            raise ConflictError(
                "Published executable normalization changed; "
                "publish a validated revision"
            )
        return revision, design, compiled.definition

    async def _predecessor(self, request):
        predecessor = (
            await self.session.get(MonitoringService, request.replace_service_id)
            if request.replace_service_id
            else None
        )
        if request.replace_service_id and (
            predecessor is None
            or predecessor.desired_state != "running"
            or predecessor.stop_requested_at is not None
        ):
            raise ConflictError("The service being replaced is no longer running")
        if predecessor is not None and not predecessor.launch_config:
            raise ConflictError(
                "Capture the existing monitor configuration before replacement"
            )
        return predecessor

    async def _bindings(self, request, definition, performance):
        snapshot = await read_collection_runtime(self.session)
        if not is_applied(snapshot.collection, snapshot.revision):
            raise ConflictError("Wait for the collection configuration to be applied")
        streams = {
            stream.definition.id: stream
            for stream in snapshot.catalog.streams(selected_only=True)
        }
        if set(request.bindings) != {slot.id for slot in definition.input_slots}:
            raise ValidationError("Bind every named input slot exactly once")
        if len(set(request.bindings.values())) != len(request.bindings):
            raise ValidationError("Each input must bind a distinct catalogue reading")
        try:
            selected = {
                slot: streams[reading] for slot, reading in request.bindings.items()
            }
        except KeyError as exc:
            raise ValidationError(
                "Input bindings require selected catalogue readings"
            ) from exc
        for slot in definition.input_slots:
            stream = selected[slot.id]
            if stream.value_type != slot.value_type:
                raise ValidationError(
                    f"Input slot '{slot.id}' expects a {slot.value_type} reading, "
                    f"not {stream.value_type}"
                )
        topics = [selected[slot.id].accepted_topic for slot in definition.input_slots]
        keys = derive_monitoring_sensor_keys(
            topics, sensor_key_strategy=performance.sensor_key_strategy
        )
        key_by_topic = dict(zip(topics, keys, strict=True))
        bindings = [
            BoundInput(
                slot_id=slot.id,
                reading_id=selected[slot.id].definition.id,
                entity_id=selected[slot.id].charger_id,
                accepted_topic=selected[slot.id].accepted_topic,
                input_key=key_by_topic[selected[slot.id].accepted_topic],
                unit=selected[slot.id].definition.unit,
                value_type=selected[slot.id].value_type,
            )
            for slot in definition.input_slots
        ]
        return performance, topics, bindings, snapshot

    @staticmethod
    def _silence_limits(bindings, snapshot) -> dict[str, int]:
        """The catalogue's silence limit of each bound reading that sets one."""
        readings = {item.id: item for item in snapshot.catalog.document.streams}
        return {
            binding.input_key: limit
            for binding in bindings
            if (limit := readings[binding.reading_id].max_silence_seconds)
        }

    async def _binding_metadata(self, bindings, snapshot, fingerprint):
        document = snapshot.catalog.document
        readings = {item.id: item for item in document.streams}
        devices = {item.id: item for item in document.devices}
        sources = {item.id: item for item in document.connections}
        metadata = []
        for binding in bindings:
            reading = readings[binding.reading_id]
            source = sources[reading.connection_id]
            device = devices.get(reading.device_id)
            metadata.append(
                PipelineReadingMetadata(
                    slot_id=binding.slot_id,
                    reading_id=reading.id,
                    label=reading.label,
                    unit=reading.unit,
                    value_type=reading.value_type,
                    entity_id=binding.entity_id,
                    device_id=reading.device_id,
                    entity_label=device.label if device else source.label,
                    source_id=source.id,
                    source_label=source.label,
                    accepted_topic=binding.accepted_topic,
                    collection_policy=reading.policy or document.default_policy,
                )
            )
        system_revision = await self.session.scalar(
            select(SystemConfiguration.revision).where(SystemConfiguration.id == 1)
        )
        return PipelineBindingMetadata(
            system_revision=system_revision,
            collection_revision=snapshot.revision,
            collection_generation=snapshot.catalog.generation,
            collection_fingerprint=fingerprint,
            readings=metadata,
        )

    async def _claims(self, request, predecessor, bindings, topics):
        pending = await pending_activations(self.session)
        if any(
            item.predecessor_service_id == request.replace_service_id
            and request.replace_service_id
            for item in pending
        ):
            raise ConflictError("Another activation already replaces this service")
        requested_ids = sorted(
            {binding.reading_id for binding in bindings}
            | set(claimed_reading_ids(predecessor))
        )
        claims = sorted(
            set(topics) | set(predecessor.mqtt_topic if predecessor else [])
        )

        def _overlaps(item, fallback_topics) -> bool:
            item_ids = claimed_reading_ids(item)
            if requested_ids and item_ids:
                return first_reading_overlap(requested_ids, item_ids) is not None
            return first_overlap(claims, fallback_topics) is not None

        starting = next(
            (item for item in pending if _overlaps(item, item.claim_topics)),
            None,
        )
        if starting is not None:
            raise ConflictError(
                f"{_named(starting.launch_config, starting.service_id)} is starting "
                "on one of these readings, and a reading can belong to only one "
                "monitoring service. Wait until its start settles, or bind other "
                "readings."
            )
        active = list(
            (
                await self.session.scalars(
                    select(MonitoringService).where(monitor_claim_condition())
                )
            ).all()
        )
        holder = next(
            (
                item
                for item in active
                if item.id != request.replace_service_id
                and _overlaps(item, item.mqtt_topic or [])
            ),
            None,
        )
        if holder is not None:
            raise ConflictError(
                "A reading can belong to only one monitoring service, and "
                f"{_named(holder.launch_config, holder.id)} already watches one "
                "of these. Bind other readings, or replace that monitor."
            )
        owners = claim_owners(
            active,
            pending,
            released=[request.replace_service_id] if request.replace_service_id else [],
        )
        limit = get_tactic_settings().config.radar_max_active_monitors
        if len(owners) >= limit:
            raise ConflictError(
                f"RADAR capacity reached: {len(owners)} of {limit} monitors run or "
                "start. Stop another monitor before activation"
            )
        return claims

    async def cancel(self, identifier):
        await lock_collection_configuration(self.session)
        await require_application_writes(self.session)
        row = await self._row(identifier, lock=True)
        if transitions.cancel_refused(
            phase=row.phase, retirement_started=row.retirement_started
        ):
            await self.session.rollback()
            raise ConflictError(RETIRED_PREDECESSOR)
        if row.phase not in TERMINAL_ACTIVATION_PHASES:
            row.cancel_requested = True
            row.updated_at = datetime.now(UTC)
            await self.session.commit()
        return activation_view(row)

    async def advance(self, identifier):
        await lock_collection_configuration(self.session)
        await require_application_writes(self.session)
        row = await self._row(identifier, lock=True)
        now = datetime.now(UTC)
        if row.phase in TERMINAL_ACTIVATION_PHASES or (
            row.controller_token and row.lease_expires_at and row.lease_expires_at > now
        ):
            await self.session.commit()
            return
        token = str(uuid4())
        row.controller_token = token
        row.lease_expires_at = now + timedelta(
            seconds=get_tactic_settings().config.pipeline_preflight_timeout_seconds
            + 120
        )
        started_phase, started_error = row.phase, row.error
        run = await self.session.get(PipelineRun, row.run_id, populate_existing=True)
        budget = get_tactic_settings().config.pipeline_phase_timeout_seconds
        self._apply(
            row,
            transitions.leased(
                row.phase,
                cancel_requested=row.cancel_requested,
                run_ended=run.ended_at is not None,
                run_error=run.error,
                expired=transitions.phase_expired(
                    row.phase, row.phase_entered_at or row.created_at, now, budget
                ),
                budget_seconds=budget,
            ),
        )
        phase = row.phase
        await self.session.commit()
        try:
            operation = {
                "preflighting": self._preflight,
                "validated": self._validated,
                "retiring": self._retire,
                "starting": self._start,
                "awaiting_heartbeat": self._verify,
                "cancelling": self._cancel,
            }[phase]
            await operation(row, token)
        except ActivationOwnershipLost:
            await self.session.rollback()
        except PreflightRejected as exc:
            await self._record_controller_error(
                identifier, token, phase, exc, reject=True
            )
        except Exception as exc:
            await self._record_controller_error(identifier, token, phase, exc)
        finally:
            await self.session.rollback()
            await lock_collection_configuration(self.session)
            current = await self._row(identifier, lock=True)
            if current.controller_token == token:
                current.controller_token = None
                current.lease_expires_at = None
                current.updated_at = datetime.now(UTC)
                self._record_progress(current, started_phase, started_error)
            await self.session.commit()

    @staticmethod
    def _enter_phase(row, phase):
        # Commit the deadline with its phase, before remote work can interrupt us.
        if row.phase != phase:
            row.phase = phase
            row.phase_entered_at = row.updated_at = datetime.now(UTC)

    @classmethod
    def _apply(cls, row, transition: transitions.Transition, run=None):
        """Record a transition on the activation and, if it says so, its run."""
        if transition.cancel:
            row.cancel_requested = True
        if transition.record_error:
            row.error = transition.error
        cls._enter_phase(row, transition.phase)
        if run is not None and transition.run_status is not None:
            run.status = transition.run_status

    def _record_progress(self, row, started_phase, started_error):
        """One run event per phase change or new error; retries add none."""
        changed = row.phase != started_phase
        if not changed and (row.error is None or row.error == started_error):
            return
        self.session.add(
            run_event(
                row.run_id,
                "activation_phase" if changed else "activation_error",
                stage=row.phase,
                detail={"from": started_phase, "error": row.error},
            )
        )

    async def _record_controller_error(
        self, identifier, token, phase, error, *, reject=False
    ):
        await self.session.rollback()
        try:
            current = await self._owned_row(identifier, token, phase)
        except ActivationOwnershipLost:
            return
        message = (str(error) if reject else f"{type(error).__name__}: {error}")[:4000]
        if reject:
            if isinstance(error, PreflightRejected) and error.issues:
                current.preflight = {
                    "ok": False,
                    "issues": [issue.model_dump(mode="json") for issue in error.issues],
                }
            self._apply(current, transitions.rejected(message))
        else:
            current.error = message
        await self.session.commit()
        if not reject:
            logger.exception(
                "Pipeline activation requires retry activation_id=%s", identifier
            )

    async def _require_deleting(self, service_id):
        """Hand an unconfirmed shutdown to the reconciler once delete is durable.

        The row keeps its claim until the reconciler confirms removal and
        purges it, so ending the activation now cannot free the inputs early.
        """
        await self.session.rollback()
        service = await self.session.get(
            MonitoringService, service_id, populate_existing=True
        )
        if service is not None and (
            service.desired_state != "deleted" or service.stop_requested_at is None
        ):
            raise RuntimeError("Cancelled successor shutdown is not yet confirmed")
        logger.warning(
            "Cancelled successor shutdown continues in reconciliation service_id=%s",
            service_id,
        )

    async def _validated(self, row, token):
        row = await self._owned_row(row.id, token, "validated")
        config = RadarStartConfig.model_validate(row.launch_config)
        reading_ids = [binding.reading_id for binding in config.pipeline.bindings]
        fingerprint = await monitoring_collection_fingerprint(
            self.session, config.mqtt_topics, reading_ids=reading_ids or None
        )
        if fingerprint != row.collection_fingerprint:
            raise PreflightRejected("Inputs changed after runtime preflight")
        self._apply(
            row,
            transitions.validated(
                cancel_requested=row.cancel_requested,
                has_predecessor=row.predecessor_service_id is not None,
            ),
        )
        await self.session.commit()

    async def _preflight(self, row, token):
        row = await self._owned_row(row.id, token, "preflighting")
        validator = PipelinePreflight(self.workloads)
        await self.session.commit()
        if row.image_digest is None:
            image = await validator.resolve_image()
            row = await self._owned_row(row.id, token, "preflighting")
            row.image_digest = image
            config = RadarStartConfig.model_validate(row.launch_config).model_copy(
                update={"runtime_image": image}
            )
            row.launch_config = config.model_dump(mode="json")
            run = await self.session.get(PipelineRun, row.run_id)
            run.launch_config = row.launch_config
            await self.session.commit()
        config = RadarStartConfig.model_validate(row.launch_config)
        report = await validator.run(row.id, config.pipeline, row.image_digest)
        row = await self._owned_row(row.id, token, "preflighting")
        reading_ids = [binding.reading_id for binding in config.pipeline.bindings]
        expected = await monitoring_collection_fingerprint(
            self.session, config.mqtt_topics, reading_ids=reading_ids or None
        )
        if (
            expected != row.collection_fingerprint
            or report["catalog_id"] != pipeline_catalog_id()
        ):
            raise PreflightRejected(
                "Inputs or runtime catalogue changed during preflight"
            )
        row.preflight = report
        self._apply(row, transitions.preflighted(cancel_requested=row.cancel_requested))
        await self.session.commit()

    async def _retire(self, row, token):
        row = await self._owned_row(row.id, token, "retiring")
        if early := transitions.retiring(cancel_requested=row.cancel_requested):
            self._apply(row, early)
            await self.session.commit()
            return
        predecessor = await self.session.get(
            MonitoringService, row.predecessor_service_id
        )
        refusal = transitions.retirement_refusal(
            retirement_started=row.retirement_started,
            exists=predecessor is not None,
            lifecycle_version=predecessor and predecessor.lifecycle_version,
            expected_version=row.predecessor_lifecycle_version,
            desired_state=predecessor and predecessor.desired_state,
            stop_requested=bool(predecessor and predecessor.stop_requested_at),
        )
        if refusal is not None:
            raise PreflightRejected(refusal)
        row.retirement_started = True
        if predecessor is not None:
            orchestration = self._orchestration()
            if not await orchestration.retire_service(predecessor):
                raise RuntimeError("Predecessor shutdown is not yet confirmed")
        else:
            await self.session.commit()
            await self.workloads.remove_intent(row.predecessor_service_id, None)
        row = await self._owned_row(row.id, token, "retiring")
        self._apply(row, transitions.retired(cancel_requested=row.cancel_requested))
        await self.session.commit()

    async def _start(self, row, token):
        row = await self._owned_row(row.id, token, "starting")
        config = RadarStartConfig.model_validate(row.launch_config)
        await self.session.commit()
        orchestration = self._orchestration()
        await orchestration.create_radar_service(
            config, activation_id=row.id, execution_service_id=row.service_id
        )
        row = await self._owned_row(row.id, token, "starting")
        row.heartbeat_deadline = datetime.now(UTC) + timedelta(
            seconds=get_tactic_settings().config.pipeline_heartbeat_timeout_seconds
        )
        run = await self.session.get(
            PipelineRun, row.run_id, with_for_update=True, populate_existing=True
        )
        self._apply(
            row,
            transitions.started(
                cancel_requested=row.cancel_requested,
                run_live=run.ended_at is None and run.status != "failed",
                run_error=run.error,
            ),
            run,
        )
        await self.session.commit()

    async def _verify(self, row, token):
        row = await self._owned_row(row.id, token, "awaiting_heartbeat")
        run = await self.session.get(
            PipelineRun, row.run_id, with_for_update=True, populate_existing=True
        )
        service = await self.session.get(
            MonitoringService,
            row.service_id,
            with_for_update=True,
            populate_existing=True,
        )
        now = datetime.now(UTC)
        first_heartbeat = (
            (
                RadarOperationalStatus.model_validate(
                    service.operational_status or {}
                ).first_heartbeat_at
                or service.operational_updated_at
            )
            if service
            else None
        )
        healthy = (
            service is not None
            and service.operational_updated_at is not None
            and heartbeat_age_seconds(service.operational_updated_at, now)
            <= PIPELINE_ACTIVATION_HEARTBEAT_MAX_AGE_SECONDS
            and first_heartbeat is not None
            and (
                row.heartbeat_deadline is None
                or first_heartbeat <= row.heartbeat_deadline
            )
        )
        transition = transitions.verified(
            transitions.Heartbeat(
                service_exists=service is not None,
                run_ended=run.ended_at is not None,
                desired_running=service is not None
                and service.desired_state == "running",
                stop_requested=service is not None
                and service.stop_requested_at is not None,
                failed=service is not None and service.operational_stage == "failed",
                healthy=healthy,
                deadline_passed=row.heartbeat_deadline is not None
                and now >= row.heartbeat_deadline,
            )
        )
        if transition is not None:
            self._apply(row, transition, run)
            if transition.phase == "succeeded" and row.predecessor_service_id:
                await carry_monitor_favorites(
                    self.session, row.predecessor_service_id, row.service_id
                )
        await self.session.commit()

    async def _cancel(self, row, token):
        row = await self._owned_row(row.id, token, "cancelling")
        run = await self.session.get(
            PipelineRun, row.run_id, with_for_update=True, populate_existing=True
        )
        if run.ended_at is None and run.status != "failed":
            run.status = transitions.run_end_status(error=row.error)
            run.error = row.error
            run.ended_at = datetime.now(UTC)
            service = await self.session.get(MonitoringService, row.service_id)
            if service is not None and run.final_status is None:
                run.final_status = service.operational_status
        await self.session.commit()
        row = await self._owned_row(row.id, token, "cancelling")
        service = await self.session.get(MonitoringService, row.service_id)
        if service is not None:
            if not await self._orchestration().retire_service(service):
                await self._require_deleting(row.service_id)
        else:
            await self.session.commit()
            await self.workloads.remove_intent(row.service_id, None)
        row = await self._owned_row(row.id, token, "cancelling")
        await self.session.commit()
        # A preflight job under this name that is not ours keeps the activation
        # cancelling, with the reason, until its owner removes it.
        await PipelinePreflight(self.workloads).remove_for(row.id)
        row = await self._owned_row(row.id, token, "cancelling")
        self._apply(row, transitions.ended(error=row.error))
        await self.session.commit()
