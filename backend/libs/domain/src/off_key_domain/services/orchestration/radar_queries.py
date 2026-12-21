"""Read projections of monitoring services for the TACTIC API."""

from datetime import UTC, datetime, timedelta
from typing import Any

from off_key_core.db.collection_runtime import read_collection_runtime
from off_key_core.db.models import Anomaly, MonitoringService
from off_key_core.db.pipeline_claims import claimed_reading_ids
from off_key_core.schemas.system_collection import SystemCollectionDefinition
from off_key_core.utils.timestamps import as_utc
from sqlalchemy import func, not_, select

from ..pipelines.history import origins
from .monitor_intent import meant_to_run
from .radar_status import derive_operational_status, name_inputs_by_reading

ALARM_DAY = timedelta(hours=24)
LAST_ALARM_WINDOW = timedelta(days=30)


def _watched_reading_ids(
    service: MonitoringService, _catalogue: SystemCollectionDefinition
) -> list[str]:
    return sorted(claimed_reading_ids(service))


async def alarm_activity(
    session, service_ids: list[str], now: datetime | None = None
) -> dict[str, tuple[int, datetime]]:
    """Each monitor's alarms of the last 24 hours and its newest of the last 30 days.

    Monitors without an alarm in the last 30 days are left out.
    """
    if not service_ids:
        return {}
    now = now or datetime.now(UTC)
    result = await session.execute(
        select(
            Anomaly.service_id,
            func.count().filter(Anomaly.timestamp >= now - ALARM_DAY),
            func.max(Anomaly.timestamp),
        )
        .where(
            Anomaly.service_id.in_(service_ids),
            Anomaly.timestamp >= now - LAST_ALARM_WINDOW,
        )
        .group_by(Anomaly.service_id)
    )
    return {
        service_id: (count, as_utc(latest))
        for service_id, count, latest in result.all()
    }


def _created_at(service: MonitoringService) -> str | None:
    # The column has no time zone and holds UTC. Without an offset a browser
    # reads the value as its own local time.
    return as_utc(service.created_at).isoformat() if service.created_at else None


async def find_service(session, service_id: str):
    result = await session.execute(
        select(MonitoringService).where(MonitoringService.id == service_id)
    )
    return result.scalars().first()


def _shadow(launch: dict) -> bool:
    """Whether the service records its alarms without raising them."""
    return bool(launch.get("shadow"))


def _public_status(status: dict[str, Any], launch: dict) -> dict[str, Any]:
    section = launch.get("pipeline") or launch.get("component_graph") or {}
    bindings = section.get("bindings") if isinstance(section, dict) else None
    return name_inputs_by_reading(status, bindings) or {}


def _origin(origin) -> dict[str, Any] | None:
    return origin.model_dump(mode="json") if origin is not None else None


def service_summary(
    service: MonitoringService,
    catalogue: SystemCollectionDefinition,
    probe: tuple[str, dict[str, str]] | None = None,
    origin=None,
    alarms: tuple[int, datetime] | None = None,
) -> dict[str, Any]:
    configuration = service.launch_config or {}
    monitoring = configuration.get("monitoring") or {}
    workload_status, labels = probe if probe is not None else (None, {})
    operational_status = _public_status(
        derive_operational_status(service, workload_status), configuration
    )
    # Large graph snapshots are returned only for the selected service.
    operational_status.pop("pipeline_state", None)
    has_component_graph = bool(configuration.get("component_graph"))
    summary = {
        "id": service.id,
        "workload_id": service.workload_id,
        "service_name": service.service_name,
        "display_name": configuration.get("display_name"),
        "monitoring_strategy": (
            labels.get("monitoring_strategy")
            if labels
            else monitoring.get("strategy")
            or ("component_graph" if has_component_graph else None)
        ),
        "model_type": (
            labels.get("radar_model_type")
            if labels
            else monitoring.get("model_type")
            or ("component_graph" if has_component_graph else None)
        ),
        # Catalogue readings the monitor watches; its topics stay inside.
        "stream_ids": _watched_reading_ids(service, catalogue),
        "status": service.active,
        "operational_status": operational_status,
        "shadow": _shadow(configuration),
        "created_at": _created_at(service),
        "origin": _origin(origin),
        "alarms_24h": alarms[0] if alarms else 0,
        "last_alarm_at": alarms[1].isoformat() if alarms else None,
    }
    if probe is not None:
        summary["workload_status"] = workload_status
    return summary


class RadarServiceQueries:
    def __init__(self, session, workloads):
        self.session = session
        self.workloads = workloads

    async def list(
        self, *, active: bool | None = None, include_workload_status: bool = False
    ) -> list[dict[str, Any]]:
        """List services; workload labels override saved strategy when probed.

        ``active`` keeps the monitors meant to run (True) or every other (False).
        """
        query = select(MonitoringService)
        if active is not None:
            query = query.where(meant_to_run() if active else not_(meant_to_run()))

        result = await self.session.execute(query)
        services = result.scalars().all()
        catalogue = (await read_collection_runtime(self.session)).catalog
        ids = [service.id for service in services]
        found = await origins(self.session, ids)
        alarms = await alarm_activity(self.session, ids)

        if not include_workload_status:
            return [
                service_summary(
                    service,
                    catalogue,
                    origin=found.get(service.id),
                    alarms=alarms.get(service.id),
                )
                for service in services
            ]

        # One read answers the whole listing.
        probes = await self.workloads.statuses_and_labels(
            [item.workload_id for item in services]
        )
        return [
            service_summary(
                service, catalogue, probe, found.get(service.id), alarms.get(service.id)
            )
            for service, probe in zip(services, probes, strict=True)
        ]

    async def get(self, service_id: str) -> dict[str, Any] | None:
        """One service; saved configuration wins over workload labels."""
        service = await find_service(self.session, service_id)
        if not service:
            return None
        catalogue = (await read_collection_runtime(self.session)).catalog

        # The pool's report of the workload
        workload_status, labels = await self.workloads.get_status_and_labels(
            service.workload_id
        )

        configuration = getattr(service, "launch_config", None) or {}
        monitoring = configuration.get("monitoring") or {}
        component_graph = configuration.get("component_graph")
        alarms = (await alarm_activity(self.session, [service.id])).get(service.id)
        config_payload: dict[str, Any] = {
            "monitoring": monitoring,
            "performance_config": configuration.get("performance_config") or {},
        }
        if isinstance(component_graph, dict):
            config_payload["component_graph"] = component_graph

        return {
            "id": service.id,
            "workload_id": service.workload_id,
            "service_name": service.service_name,
            "display_name": configuration.get("display_name"),
            "configuration": config_payload,
            "stream_ids": _watched_reading_ids(service, catalogue),
            "status": service.active,
            "workload_status": workload_status,
            "operational_status": _public_status(
                derive_operational_status(service, workload_status),
                configuration,
            ),
            "monitoring_strategy": monitoring.get("strategy")
            or ("component_graph" if component_graph else None)
            or labels.get("monitoring_strategy"),
            "model_type": monitoring.get("model_type")
            or ("component_graph" if component_graph else None)
            or labels.get("radar_model_type"),
            "shadow": _shadow(configuration),
            "created_at": _created_at(service),
            "origin": _origin(
                (await origins(self.session, [service.id])).get(service.id)
            ),
            "alarms_24h": alarms[0] if alarms else 0,
            "last_alarm_at": alarms[1].isoformat() if alarms else None,
        }
