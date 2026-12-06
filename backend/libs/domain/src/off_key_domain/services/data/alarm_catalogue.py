"""Name stored alarms with catalogue devices and readings, and turn catalogue
queries into alarm filters. Alarms are stored by catalogue reading id."""

from collections.abc import Iterable

from off_key_core.db.models import Anomaly
from off_key_core.schemas.alarms import Alarm, AlarmQuery, AlarmReadingCount
from off_key_core.schemas.system import SystemSnapshot

from ...errors import NotFoundError, ValidationError
from ...repositories.anomaly_filters import AnomalyFilters


class AlarmCatalogue:
    """Catalogue ids and names for alarms.

    A reading belongs to its device, or to its broker when it has none. A
    reading the catalogue no longer has is left out of what an alarm reports.
    """

    def __init__(self, snapshot: SystemSnapshot):
        document = snapshot.document
        brokers = {item.id: item.label for item in document.connections}
        devices = {item.id: item.label for item in document.devices}
        self._labels = {stream.id: stream.label for stream in document.streams}
        self._devices: dict[str, list[str]] = {item: [] for item in devices}
        # The device, or broker, behind each reading, and the name to show.
        self._owners: dict[str, str] = {}
        self._owner_names: dict[str, tuple[str | None, str | None]] = {}
        for stream in document.streams:
            device_id = stream.device_id if stream.device_id in devices else None
            if device_id is not None:
                self._devices[device_id].append(stream.id)
            self._owners[stream.id] = device_id or f"broker:{stream.connection_id}"
            self._owner_names[stream.id] = (
                device_id,
                devices[device_id] if device_id else brokers.get(stream.connection_id),
            )

    @property
    def owners(self) -> dict[str, str]:
        """The device, or broker, behind each catalogue reading."""
        return self._owners

    def scope(self, stream_ids: Iterable[str]) -> tuple[frozenset[str], list[str]]:
        """These readings as a scope, and the ids the catalogue lacks."""
        selected = set(stream_ids)
        return frozenset(selected & self._labels.keys()), sorted(
            selected - self._labels.keys()
        )

    def filters(self, query: AlarmQuery) -> tuple[AnomalyFilters, list[str]]:
        scope, unknown = (
            (None, []) if query.reading_ids is None else self.scope(query.reading_ids)
        )
        narrowing = None
        if query.reading_id is not None:
            narrowing, missing = self.scope([query.reading_id])
            unknown = sorted({*unknown, *missing})
        return AnomalyFilters(
            scope=scope,
            reading=narrowing,
            service_id=query.monitor_id,
            since=query.since,
            until=query.until,
            max_p_value=query.max_p_value,
        ), unknown

    def device_scope(self, device_id: str) -> frozenset[str]:
        """Every reading of a device; 404 when the catalogue lacks the device."""
        if device_id not in self._devices:
            raise NotFoundError("Device not found")
        return frozenset(self._devices[device_id])

    def checked(self, stream_ids: Iterable[str]) -> list[str]:
        """Readings a member may raise one alarm about, in order."""
        readings = list(dict.fromkeys(stream_ids))
        if any(item not in self._labels for item in readings):
            raise NotFoundError("Reading not found")
        if len({self._owners[item] for item in readings}) > 1:
            raise ValidationError(
                "Name readings of one device, or of one broker without a device"
            )
        return readings

    def alarm(self, row: Anomaly) -> Alarm:
        reading_ids = [item for item in row.reading_ids if item in self._labels]
        device_id, device_label = (
            self._owner_names[reading_ids[0]] if reading_ids else (None, None)
        )
        return Alarm(
            alarm_id=row.alarm_id,
            timestamp=row.timestamp,
            device_id=device_id,
            device_label=device_label,
            reading_ids=reading_ids,
            reading_labels={id: self._labels[id] for id in reading_ids},
            multivariate=len(row.reading_ids) > 1,
            alarm_type=row.anomaly_type,
            value=row.anomaly_value,
            value_type=row.value_type,
            monitor_id=row.service_id or None,
        )

    def reading_count(self, reading_id: str, count: int) -> AlarmReadingCount | None:
        """Alarms of one reading; None when the catalogue lacks it."""
        if reading_id not in self._labels:
            return None
        device_id, device_label = self._owner_names[reading_id]
        return AlarmReadingCount(
            reading_id=reading_id,
            device_id=device_id,
            device_label=device_label,
            label=self._labels[reading_id],
            count=count,
        )
