"""Look up catalogue devices and readings by id.

Measurements, evidence and alarms are all stored by catalogue reading id.
"""

from collections.abc import Iterable

from off_key_core.schemas.system import SystemDevice, SystemSnapshot, SystemStream

from ...domain import NotFoundError


class CatalogueIds:
    def __init__(self, snapshot: SystemSnapshot):
        document = snapshot.document
        self._streams = {stream.id: stream for stream in document.streams}
        self._devices = {device.id: device for device in document.devices}

    def stream(self, stream_id: str) -> SystemStream:
        try:
            return self._streams[stream_id]
        except KeyError:
            raise NotFoundError("Reading not found") from None

    def device(self, device_id: str) -> SystemDevice:
        try:
            return self._devices[device_id]
        except KeyError:
            raise NotFoundError("Device not found") from None

    def devices(self) -> list[SystemDevice]:
        return list(self._devices.values())

    def device_streams(self, device_id: str) -> list[SystemStream]:
        self.device(device_id)
        return [
            stream for stream in self._streams.values() if stream.device_id == device_id
        ]

    def scope(self, stream_ids: Iterable[str]) -> frozenset[str]:
        """These readings; 404 when the catalogue lacks one."""
        return frozenset(self.stream(stream_id).id for stream_id in stream_ids)

    def device_scope(self, device_id: str) -> frozenset[str]:
        """Every reading of a device."""
        return frozenset(stream.id for stream in self.device_streams(device_id))

    def known(self, stream_ids: Iterable[str]) -> list[str]:
        """The readings the catalogue still has, in order."""
        return [stream_id for stream_id in stream_ids if stream_id in self._streams]

    def device_id(self, stream_ids: Iterable[str]) -> str | None:
        for stream_id in self.known(stream_ids):
            return self._streams[stream_id].device_id
        return None
