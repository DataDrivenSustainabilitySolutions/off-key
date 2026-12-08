"""One serial owner for CPU work and immutable, non-blocking health snapshots."""

import asyncio
import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from typing import Any, TypeVar

from .detector_handle import DetectorHandle
from .execution_errors import FatalExecutionError

T = TypeVar("T")
logger = logging.getLogger(__name__)


class DetectorRuntime:
    """Serialize model reads, inference and checkpoint encoding off the event loop.

    The service has one bounded MQTT consumer and holds its processing lock over
    evidence/checkpoint commits. Health readers consume the last complete copy;
    they never race model mutation or wait for a long inference/serialization.
    """

    def __init__(
        self,
        detector: DetectorHandle,
        *,
        snapshot_interval_seconds: float = 0.0,
    ):
        self.detector = detector
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="radar-model"
        )
        self._submission_lock = asyncio.Lock()
        self._snapshot: dict[str, Any] = {}
        self._snapshot_interval_seconds = max(0.0, snapshot_interval_seconds)
        self._snapshot_at = float("-inf")
        self._health_error_count = 0
        self._pipeline_snapshot: dict[str, Any] | None = None
        self._pipeline_snapshot_at = float("-inf")
        self._closed = False

    async def call(
        self,
        operation: Callable[..., T],
        *args: Any,
        force_snapshot: bool = False,
    ) -> T:
        async with self._submission_lock:
            if self._closed:
                raise RuntimeError("Detector runtime is closed")
            future = asyncio.get_running_loop().run_in_executor(
                self._executor, self._execute, operation, args, force_snapshot
            )
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError:
                # Thread cancellation cannot interrupt a model mutation. Retain
                # ownership until the operation finishes before allowing shutdown.
                await future
                raise

    def _execute(
        self,
        operation: Callable[..., T],
        args: tuple[Any, ...],
        force_snapshot: bool = False,
    ) -> T:
        try:
            return operation(*args)
        except FatalExecutionError:
            # The worker may stop immediately; its final failure envelope must
            # not be hidden by the normal diagnostic sampling throttle.
            self._snapshot_at = float("-inf")
            self._pipeline_snapshot_at = float("-inf")
            force_snapshot = True
            raise
        finally:
            # Diagnostics must never replace a completed inference result or its
            # original exception: the service still owns evidence for that result.
            self._refresh_snapshot(force=force_snapshot)

    def _refresh_snapshot(self, *, force: bool = False) -> None:
        primary = self.detector.primary_service
        now = time.monotonic()
        should_refresh_health = (
            force
            or self._snapshot_interval_seconds <= 0.0
            or now - self._snapshot_at >= self._snapshot_interval_seconds
        )
        try:
            # Publish finished background training before reading statistics.
            primary.refresh_background_state()
            if should_refresh_health:
                snapshot = deepcopy(self.detector.get_health_info())
                snapshot["health_snapshot_error"] = None
                snapshot["health_snapshot_error_count"] = self._health_error_count
                self._snapshot = snapshot
                self._snapshot_at = now
        except Exception as error:
            self._health_error_count += 1
            # The last snapshot is immutable. A shallow copy preserves its last
            # coherent model statistics without repeating a failing deep copy.
            snapshot = dict(self._snapshot)
            if snapshot.get("state") != "failed":
                snapshot["state"] = "degraded"
            snapshot["health_snapshot_error"] = f"{type(error).__name__}: {error}"
            snapshot["health_snapshot_error_count"] = self._health_error_count
            self._snapshot = snapshot
            self._snapshot_at = now
            logger.exception("event=radar.detector_health_snapshot_failed")
        # The serial owner publishes one detached diagnostic envelope, at most
        # once per second. Per-observation evidence keeps its small model info.
        if force or now - self._pipeline_snapshot_at >= 1.0:
            try:
                self._pipeline_snapshot = primary.get_pipeline_state()
                self._pipeline_snapshot_at = now
            except Exception:
                self._health_error_count += 1
                logger.exception("event=radar.pipeline_diagnostic_snapshot_failed")

    async def refresh(self) -> None:
        await self.call(lambda: None, force_snapshot=True)

    def get_health_info(self) -> dict[str, Any]:
        snapshot = deepcopy(self._snapshot)
        if self._pipeline_snapshot is not None:
            snapshot.setdefault("primary_service_stats", {})["pipeline_state"] = (
                deepcopy(self._pipeline_snapshot)
            )
        return snapshot

    async def stop(self) -> None:
        async with self._submission_lock:
            if self._closed:
                return
            self._closed = True
            await asyncio.to_thread(self._executor.shutdown, wait=True)
