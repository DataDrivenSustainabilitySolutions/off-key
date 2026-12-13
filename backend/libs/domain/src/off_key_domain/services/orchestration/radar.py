import uuid
from datetime import UTC, datetime
from typing import Any

from off_key_core.config.logs import logger
from off_key_core.db.collection import (
    lock_collection_configuration,
)
from off_key_core.db.collection_runtime import monitoring_collection_fingerprint
from off_key_core.db.maintenance import require_application_writes
from off_key_core.db.models import (
    Agent,
    MonitoringService,
    PipelineActivation,
    PipelineRun,
    User,
)
from off_key_core.db.pipeline_claims import (
    claim_owners,
    claimed_reading_ids,
    first_overlap,
    first_reading_overlap,
    monitor_claim_condition,
    pending_activations,
)
from off_key_core.db.pipeline_locks import lock_execution_records
from off_key_core.schemas.radar import (
    RadarOperationalStatus,
    RadarStartConfig,
    validate_service_name,
)
from off_key_core.utils.mqtt_topics import (
    normalize_telemetry_topic_filters,
)
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ...config.config import get_tactic_settings
from ...errors import ForbiddenError, ValidationError
from ..pipelines import history
from .ended_monitors import EndedData, EndedMonitors
from .monitor_intent import mark_deleting, purge_service_rows, retire_workload
from .radar_launch import build_monitor_launch
from .radar_lifecycle import RadarLifecycleController
from .radar_queries import RadarServiceQueries, find_service
from .radar_status import (
    TERMINAL_WORKLOAD_STATES,
)
from .radar_workloads import RadarWorkloadManager


class RadarOrchestrationService:
    """
    Service responsible for orchestrating RADAR
    (MQTT Real-Time Anomaly Detector) containers.

    This service handles:
    - Creating RADAR containers with specific model and parameters
    - Managing RADAR service lifecycle (start, stop, status)
    - Parsing and applying environment variables from RADAR configuration
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        workloads: RadarWorkloadManager | None = None,
    ):
        self.session: AsyncSession = session
        self._workloads = workloads
        logger.info("RadarOrchestrationService initialized.")

    @property
    def workloads(self):
        if self._workloads is None:
            self._workloads = RadarWorkloadManager()
        return self._workloads

    @workloads.setter
    def workloads(self, value):
        self._workloads = value

    async def create_radar_service(
        self,
        config: RadarStartConfig,
        *,
        deployment_revision: str | None = None,
        activation_id: str | None = None,
        execution_service_id: str | None = None,
    ) -> MonitoringService:
        """Claim catalog sensors and launch the validated RADAR configuration."""
        if activation_id is None and deployment_revision is None:
            raise ValueError(
                "Monitors start only from a pipeline activation or a release"
            )
        mqtt_topics = config.mqtt_topics
        reading_ids = [binding.reading_id for binding in config.pipeline.bindings]
        container_name = config.container_name
        await lock_collection_configuration(self.session)
        await require_application_writes(
            self.session, deployment_revision=deployment_revision
        )
        activation = await self._activation_for_launch(
            config, activation_id, execution_service_id
        )
        collection_fingerprint = await self._collection_fingerprint(
            mqtt_topics, reading_ids=reading_ids or None
        )
        if (
            activation_id is not None
            and activation.collection_fingerprint != collection_fingerprint
        ):
            raise ValueError("Monitoring inputs changed since preflight")
        await self._assert_topics_available(
            mqtt_topics=mqtt_topics,
            container_name=container_name,
            activation_id=activation_id,
            reading_ids=reading_ids or None,
        )
        db_service_id = execution_service_id or str(uuid.uuid4())
        config_fingerprint = build_monitor_launch(
            service_id=db_service_id,
            lifecycle_version=1,
            collection_fingerprint=collection_fingerprint,
            config=config,
            validate_params=True,
        ).fingerprint()

        # Check if service with this name already exists
        query = select(MonitoringService).where(
            MonitoringService.container_name == container_name
        )
        result = await self.session.execute(query)
        existing_service = result.scalars().first()

        if existing_service:
            if existing_service.config_fingerprint and existing_service.active:
                return await self._resume_managed_service(
                    existing_service, config_fingerprint
                )
            resolved_service = await self._resolve_existing_service_request(
                existing_service=existing_service,
                container_name=container_name,
                mqtt_topics=mqtt_topics,
                strategy=config.monitoring.strategy,
                model_type=config.monitoring.model_type,
                config_fingerprint=config_fingerprint,
                deployment_revision=deployment_revision,
            )
            if resolved_service:
                return resolved_service
            # A legacy inspection/removal deliberately ended its transaction.
            # Validate the prepared launch again after reacquiring the claim lock.
            await lock_collection_configuration(self.session)
            await require_application_writes(
                self.session, deployment_revision=deployment_revision
            )
            if (
                await self._collection_fingerprint(
                    mqtt_topics, reading_ids=reading_ids or None
                )
                != collection_fingerprint
            ):
                raise ValueError(
                    "Monitoring inputs changed during workload inspection; retry start"
                )
            await self._assert_topics_available(
                mqtt_topics=mqtt_topics,
                container_name=container_name,
                activation_id=activation_id,
                reading_ids=reading_ids or None,
            )

        # Commit desired state and its sensor claim before any external mutation.
        # Even cancellation or a lost pool reply now leaves a recoverable owner.
        service_record = MonitoringService(
            id=db_service_id,
            container_id=None,
            container_name=container_name,
            mqtt_topic=mqtt_topics,
            # The column has no time zone; every reader takes it as UTC.
            created_at=datetime.now(UTC).replace(tzinfo=None),
            desired_state="running",
            lifecycle_version=1,
            config_fingerprint=config_fingerprint,
            collection_fingerprint=collection_fingerprint,
            operational_stage="starting",
            operational_status=RadarOperationalStatus(stage="starting").model_dump(
                mode="json", exclude_none=True
            ),
            operational_updated_at=None,
            launch_config=config.model_dump(mode="json"),
        )
        try:
            self.session.add(service_record)
            await self.session.commit()
        except BaseException:
            await self.session.rollback()
            raise
        return await RadarLifecycleController(
            self.session, self.workloads
        ).complete_creation(db_service_id)

    async def _activation_for_launch(self, config, activation_id, service_id):
        if activation_id is None:
            return None
        activation = await self.session.get(
            PipelineActivation, activation_id, populate_existing=True
        )
        run = await self.session.get(PipelineRun, config.pipeline.run_id)
        if (
            activation is None
            or activation.service_id != service_id
            or activation.phase != "starting"
            or activation.cancel_requested
            or run is None
            or run.ended_at is not None
        ):
            raise ValueError("Pipeline activation no longer owns a starting run")
        if activation.launch_config != config.model_dump(mode="json"):
            raise ValueError("Pipeline launch differs from its persisted activation")
        return activation

    async def _collection_fingerprint(
        self, topics, *, reading_ids: list[str] | None = None
    ):
        return await monitoring_collection_fingerprint(
            self.session, topics, reading_ids=reading_ids
        )

    async def _assert_topics_available(
        self,
        *,
        mqtt_topics: list[str],
        container_name: str,
        activation_id: str | None = None,
        reading_ids: list[str] | None = None,
    ) -> None:
        """Serialize claims and reject overlap with another active service."""
        bind = getattr(self.session, "bind", None)
        dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
        if dialect_name == "postgresql":
            await self.session.execute(
                text(
                    "SELECT pg_advisory_xact_lock("
                    "hashtext('off-key-radar-sensor-assignments'))"
                )
            )

        active_services = await self._reconcile_active_topic_claims()
        activations = await self._pipeline_claims(
            mqtt_topics, activation_id, reading_ids=reading_ids
        )
        limit = get_tactic_settings().config.radar_max_active_monitors
        if (
            len(claim_owners(active_services, activations)) >= limit
            and activation_id is None
            and not any(
                service.container_name == container_name for service in active_services
            )
        ):
            raise ValueError(
                f"RADAR capacity reached ({limit} active or pending monitors). "
                "Stop a monitor or increase the operator capacity limit."
            )
        for active_service in active_services:
            if active_service.container_name == container_name:
                continue
            active_reading_ids = claimed_reading_ids(active_service)
            if reading_ids and active_reading_ids:
                shared_reading = first_reading_overlap(reading_ids, active_reading_ids)
                if shared_reading is not None:
                    raise ValueError(
                        f"Reading '{shared_reading}' is already watched by active "
                        f"service '{active_service.container_name}'. A reading can "
                        "belong to only one monitoring service."
                    )
                continue
            overlap = first_overlap(mqtt_topics, active_service.mqtt_topic or [])
            if overlap is not None:
                requested_topic, active_topic = overlap
                raise ValueError(
                    f"MQTT topic '{requested_topic}' overlaps active service "
                    f"'{active_service.container_name}' topic "
                    f"'{active_topic}'. A sensor stream can belong to only "
                    "one monitoring service."
                )

    async def _pipeline_claims(
        self, topics, activation_id, *, reading_ids: list[str] | None = None
    ):
        activations = await pending_activations(self.session)
        for activation in activations:
            if activation.id == activation_id:
                continue
            claimed_ids = claimed_reading_ids(activation)
            if reading_ids and claimed_ids:
                if first_reading_overlap(reading_ids, claimed_ids) is not None:
                    raise ValueError(
                        "A pending pipeline activation reserves requested inputs"
                    )
                continue
            if first_overlap(topics, activation.claim_topics) is not None:
                raise ValueError(
                    "A pending pipeline activation reserves requested inputs"
                )
        return activations

    async def _reconcile_active_topic_claims(self) -> list[MonitoringService]:
        result = await self.session.execute(
            select(MonitoringService).where(monitor_claim_condition())
        )
        return list(result.scalars().all())

    async def _resume_managed_service(self, service, config_fingerprint):
        if service.desired_state != "running" or service.stop_requested_at is not None:
            raise ValueError(f"RADAR service '{service.container_name}' is stopping")
        if service.config_fingerprint != config_fingerprint:
            raise ValueError(
                f"RADAR service name '{service.container_name}' already belongs "
                "to a running service with a different RADAR configuration."
            )
        service_id = service.id
        await self.session.commit()
        return await RadarLifecycleController(
            self.session, self.workloads
        ).complete_creation(service_id)

    async def _resolve_existing_service_request(
        self,
        *,
        existing_service: MonitoringService,
        container_name: str,
        mqtt_topics: list[str],
        strategy: str,
        model_type: str,
        config_fingerprint: str,
        deployment_revision: str | None = None,
    ) -> MonitoringService | None:
        """Reuse a matching live workload or clear a stale row before recreation."""
        if existing_service.stop_requested_at is not None:
            raise ValueError(
                f"RADAR service '{container_name}' is stopping after a "
                "collection change. "
                "Wait for it to stop before restarting."
            )
        service_id, workload_id = existing_service.id, existing_service.container_id
        version = existing_service.lifecycle_version
        await self.session.commit()
        workload_status, labels = await self.workloads.get_status_and_labels(
            workload_id or ""
        )
        await lock_collection_configuration(self.session)
        await require_application_writes(
            self.session, deployment_revision=deployment_revision
        )
        current = await self.session.get(
            MonitoringService, service_id, with_for_update=True, populate_existing=True
        )
        if (
            current is None
            or current.container_id != workload_id
            or current.lifecycle_version != version
            or current.stop_requested_at is not None
        ):
            raise ValueError(
                "RADAR workload changed during inspection; retry the request"
            )
        existing_service = current
        if (
            workload_status != "running"
            and workload_status not in TERMINAL_WORKLOAD_STATES
        ):
            raise ValueError(
                f"RADAR service name '{container_name}' already exists, but "
                "its workload is not confirmed stopped "
                f"(workload status: {workload_status}). "
                "Wait for the existing workload or stop it before retrying."
            )

        if workload_status != "running":
            if not await self.retire_service(existing_service):
                raise ValueError(
                    "RADAR workload removal is pending; retry after it stops"
                )
            logger.info(
                "Deleted stale RADAR service row %s before recreating %s "
                "(workload_status=%s)",
                existing_service.id,
                container_name,
                workload_status,
            )
            return None

        if existing_service.desired_state != "running":
            # Reconciliation is still stopping this workload; adopting it would
            # report a monitor that is about to stop as started.
            raise ValueError(
                f"RADAR service '{container_name}' is stopping. "
                "Wait for it to stop before restarting."
            )
        self._assert_existing_configuration(
            existing_service,
            labels,
            container_name,
            mqtt_topics,
            config_fingerprint,
            strategy,
            model_type,
        )
        logger.info("Reused existing RADAR service %s", container_name)
        return existing_service

    @staticmethod
    def _assert_existing_configuration(
        existing_service,
        labels,
        container_name,
        mqtt_topics,
        config_fingerprint,
        strategy,
        model_type,
    ):
        existing_topics = normalize_telemetry_topic_filters(existing_service.mqtt_topic)
        if existing_topics != mqtt_topics:
            raise ValueError(
                f"RADAR service name '{container_name}' already belongs to a "
                "running service with different MQTT topics."
            )

        existing_fingerprint = labels.get("radar_config_fingerprint")
        if existing_fingerprint and existing_fingerprint != config_fingerprint:
            raise ValueError(
                f"RADAR service name '{container_name}' already belongs to a "
                "running service with a different RADAR configuration."
            )

        expected_labels = {
            "monitoring_strategy": strategy,
            "radar_model_type": (model_type or "").strip().lower(),
        }
        for label_key, expected_value in expected_labels.items():
            label_value = labels.get(label_key)
            if label_value and label_value.strip().lower() != expected_value:
                raise ValueError(
                    f"RADAR service name '{container_name}' already belongs to a "
                    f"running service with a different {label_key}."
                )

    async def teardown_managed_radar_workloads(self) -> dict[str, int]:
        """
        Remove this deployment's TACTIC-managed RADAR workloads and clear their
        service records. Workloads of another stack on the cluster stay.

        Returns:
            Dict[str, int]: Cleanup summary counters.
        """
        managed_workload_ids = await self.workloads.list_managed_ids()
        target_ids = set(managed_workload_ids)

        removed_workloads = 0
        successfully_removed: set[str] = set()
        removal_failures: list[str] = []

        for workload_id in target_ids:
            try:
                removed = await self.workloads.remove(workload_id)
                if removed:
                    removed_workloads += 1
                successfully_removed.add(workload_id)
            except Exception as exc:
                removal_failures.append(f"{workload_id}: {exc}")

        db_rows_deleted = 0
        if successfully_removed:
            service_id_result = await self.session.execute(
                select(MonitoringService.id).where(
                    MonitoringService.container_id.in_(successfully_removed)
                )
            )
            service_ids = list(service_id_result.scalars().all())
            await lock_execution_records(self.session, service_ids)
            db_rows_deleted = await purge_service_rows(self.session, service_ids)
            await self.session.commit()

        if removal_failures:
            failures = "; ".join(removal_failures)
            raise RuntimeError(
                f"Failed to remove one or more managed RADAR workloads: {failures}"
            )

        return {
            "db_rows_deleted": db_rows_deleted,
            "workloads_removed": removed_workloads,
            "workloads_targeted": len(target_ids),
        }

    async def retire_service(self, service: MonitoringService) -> bool:
        """Persist delete intent, remove the worker and purge the rows."""
        try:
            if service.desired_state != "deleted" or service.stop_requested_at is None:
                mark_deleting(service)
            service_id, workload_id = service.id, service.container_id
            version = service.lifecycle_version
            await self.session.commit()
            removed_workload = await retire_workload(
                self.workloads,
                service_id,
                workload_id,
                service.config_fingerprint,
            )
            await lock_execution_records(self.session, [service_id])
            current = await self.session.get(
                MonitoringService,
                service_id,
                with_for_update=True,
                populate_existing=True,
            )
            if current is None:
                await self.session.commit()
                return True
            if (
                current.lifecycle_version != version
                or current.desired_state != "deleted"
            ):
                await self.session.rollback()
                return False
            deleted_rows = await purge_service_rows(self.session, [service_id])
            await self.session.commit()
            logger.info(
                "Deleted RADAR service %s (workload_removed=%s)",
                service.id,
                removed_workload,
            )
            return deleted_rows > 0
        except Exception as e:
            await self.session.rollback()
            logger.error("Failed to delete RADAR service %s: %s", service.id, e)
            return False

    async def delete_radar_service(self, service_id: str) -> bool:
        await lock_collection_configuration(self.session)
        await require_application_writes(self.session)
        cancelled_activation = await self._cancel_pipeline_activations(service_id)
        stmt = select(MonitoringService).where(MonitoringService.id == service_id)
        result = await self.session.execute(stmt)
        service = result.scalars().first()

        if not service:
            if cancelled_activation:
                await self.session.commit()
                return True
            logger.warning("No RADAR service found with id: %s", service_id)
            return False

        return await self.retire_service(service)

    async def delete_and_erase(self, service_id: str) -> EndedData | None:
        """Delete a monitor, then erase what it left behind; None if not found."""
        if not await self.delete_radar_service(service_id):
            return None
        return await EndedMonitors(self.session).erase(service_id)

    async def _cancel_pipeline_activations(self, service_id: str) -> bool:
        affected = [
            item
            for item in await pending_activations(self.session)
            if item.service_id == service_id
            or item.predecessor_service_id == service_id
        ]
        for activation in affected:
            activation.cancel_requested = True
            activation.updated_at = datetime.now(UTC)
        return bool(affected)

    async def stop_radar_service(
        self, service_id: str, *, deployment_revision: str | None = None
    ) -> bool:
        """Stop a monitor and remove its workload; False when there is none."""
        await lock_collection_configuration(self.session)
        await require_application_writes(
            self.session, deployment_revision=deployment_revision
        )

        service = await find_service(self.session, service_id)
        if not service:
            logger.warning("No RADAR service found with id: %s", service_id)
            return False

        await self._cancel_pipeline_activations(service.id)
        return await self.retire_service(service)

    async def stop_monitor_as(
        self, service_id: str, caller: User | Agent, note: str | None = None
    ) -> bool:
        """Stop a monitor for a member or a key, and record who did and why.

        A key stops only a shadow monitor it started, with a note; live
        monitors and other callers' monitors stay with members.
        """
        if isinstance(caller, Agent):
            if not note:
                raise ValidationError("A key stops a monitor with a note on why.")
            started = await history.starter(self.session, service_id)
            if started is None or started.agent_id != caller.id:
                raise ForbiddenError(
                    "A key stops only the monitors it started. Ask a member."
                )
            if not started.shadow:
                raise ForbiddenError(
                    "This monitor runs live, so a member stops it. Propose that."
                )
        if not await self.stop_radar_service(service_id):
            return False
        history.record(self.session, service_id, "stopped", caller, note=note)
        await self.session.commit()
        return True

    async def list_radar_services(
        self, active: bool | None = None, include_workload_status: bool = False
    ) -> list[dict[str, Any]]:
        return await RadarServiceQueries(self.session, self.workloads).list(
            active=active, include_workload_status=include_workload_status
        )

    async def rename_radar_service(self, service_id: str, display_name: str) -> bool:
        """Persist a presentation name without changing the workload or its inputs."""
        display_name = validate_service_name(display_name)
        await lock_collection_configuration(self.session)
        await require_application_writes(self.session)
        result = await self.session.execute(
            select(MonitoringService)
            .where(MonitoringService.id == service_id)
            .with_for_update()
        )
        service = result.scalars().first()
        if service is None:
            return False
        service.launch_config = {
            **(service.launch_config or {}),
            "display_name": display_name,
        }
        await self.session.commit()
        return True

    async def get_radar_service(self, service_id: str) -> dict[str, Any] | None:
        return await RadarServiceQueries(self.session, self.workloads).get(service_id)
