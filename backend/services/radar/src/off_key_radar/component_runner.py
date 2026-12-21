"""Live runner for pinned WebAssembly component graphs via `aberration-host stream`.

Keeps the host process warm across readings so RADAR can step a reviewed graph
with low latency, apply the same hold-last stale-input rule used in replays, and
snapshot or restore exact Wasmtime state across restarts.
"""

import asyncio
import contextlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_FUEL = 10_000_000
DEFAULT_TIMEOUT_SECONDS = 5.0
# Keyframe snapshots for stateful built-ins (e.g. MovingMad / HalfSpaceTrees)
# routinely exceed asyncio's 64 KiB StreamReader default on a single JSON line.
MAX_LINE_BYTES = 16 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_HOST_CALLS_PER_STEP = 16


class ComponentStepError(RuntimeError):
    """Raised when the component host stops on a tick or exits unexpectedly."""

    def __init__(
        self,
        message: str,
        *,
        node: str | None = None,
        instance: int | None = None,
        tick: int | None = None,
        time: int | None = None,
    ):
        super().__init__(message)
        self.node = node
        self.instance = instance
        self.tick = tick
        self.time = time


def _finite(value: float | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


class ComponentGraphRunner:
    """Async stdin/stdout client for `aberration-host stream`."""

    def __init__(
        self,
        *,
        command: Sequence[str],
        graph_path: Path,
        library_dir: Path,
        fuel: int = DEFAULT_FUEL,
        max_stale_ms: int | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        host_call_handler: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    ):
        if max_stale_ms is not None and max_stale_ms < 0:
            raise ValueError("max_stale_ms must be zero or positive")
        self._command = list(command)
        self._graph_path = graph_path
        self._library_dir = library_dir
        self._fuel = fuel
        self._max_stale_ms = max_stale_ms
        self._timeout_seconds = timeout_seconds
        self._host_call_handler = host_call_handler
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_buffer = bytearray()
        self._stderr_task: asyncio.Task[None] | None = None
        self._latest: dict[str, list[tuple[int, float] | None]] = {}
        self.waiting_for_model: str | None = None

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        try:
            while chunk := await stream.read(4096):
                self._stderr_buffer.extend(chunk)
                if len(self._stderr_buffer) > MAX_STDERR_BYTES:
                    del self._stderr_buffer[
                        : len(self._stderr_buffer) - MAX_STDERR_BYTES
                    ]
        except (asyncio.CancelledError, OSError):
            return

    async def _collect_stderr(self) -> str:
        task = self._stderr_task
        if task is not None and not task.done():
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                async with asyncio.timeout(min(self._timeout_seconds, 1.0)):
                    await task
        return bytes(self._stderr_buffer).decode("utf-8", "replace").strip()

    async def start(self, restore_path: Path | None = None) -> None:
        if self._process is not None:
            return
        args = [
            *self._command,
            "stream",
            str(self._graph_path),
            "--library",
            str(self._library_dir),
            "--fuel",
            str(self._fuel),
        ]
        if restore_path is not None:
            args.extend(["--restore", str(restore_path)])
        self._stderr_buffer.clear()
        self._process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=MAX_LINE_BYTES,
        )
        if self._process.stderr is not None:
            self._stderr_task = asyncio.create_task(
                self._drain_stderr(self._process.stderr)
            )

    def _resolve_lanes(
        self,
        time_ms: int,
        slots: list[tuple[int, float] | None],
        fresh: list[float | None] | None,
    ) -> list[float | None]:
        assert self._max_stale_ms is not None
        resolved: list[float | None] = []
        for index, slot in enumerate(slots):
            if fresh is not None and fresh[index] is not None:
                resolved.append(fresh[index])
            elif slot is not None and 0 <= time_ms - slot[0] <= self._max_stale_ms:
                resolved.append(slot[1])
            else:
                resolved.append(None)
        return resolved

    def _align(
        self, time_ms: int, inputs: Mapping[str, Sequence[float | None]]
    ) -> dict[str, list[float | None]]:
        cleaned = {
            name: [_finite(v) for v in values] for name, values in inputs.items()
        }
        if self._max_stale_ms is None:
            return cleaned
        for name, values in cleaned.items():
            slots = self._latest.get(name)
            if slots is None or len(slots) != len(values):
                slots = [None] * len(values)
                self._latest[name] = slots
            for index, value in enumerate(values):
                if value is not None:
                    slots[index] = (time_ms, value)
        aligned: dict[str, list[float | None]] = {}
        for name, slots in self._latest.items():
            fresh = cleaned.get(name)
            resolved = self._resolve_lanes(time_ms, slots, fresh)
            if fresh is not None or any(v is not None for v in resolved):
                aligned[name] = resolved
        return aligned

    async def _stop_stderr_task(self) -> None:
        task = self._stderr_task
        self._stderr_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _kill(self) -> None:
        process = self._process
        self._process = None
        if process is not None:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            await process.wait()
        await self._stop_stderr_task()

    async def _write_line(self, payload: Mapping[str, Any]) -> None:
        assert self._process is not None and self._process.stdin is not None
        encoded = (json.dumps(payload) + "\n").encode("utf-8")
        self._process.stdin.write(encoded)
        try:
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            await self._kill()
            detail = await self._collect_stderr()
            raise ComponentStepError(
                detail or "Component host closed stdin unexpectedly."
            ) from exc

    async def _read_message(self) -> dict[str, Any]:
        assert self._process is not None and self._process.stdout is not None
        try:
            async with asyncio.timeout(self._timeout_seconds):
                line = await self._process.stdout.readline()
        except TimeoutError as exc:
            await self._kill()
            raise ComponentStepError(
                f"Component host timed out after {self._timeout_seconds:g}s."
            ) from exc
        except ValueError as exc:
            await self._kill()
            raise ComponentStepError(
                f"Component host response exceeded {MAX_LINE_BYTES} bytes."
            ) from exc
        if not line:
            detail = await self._collect_stderr()
            await self._kill()
            raise ComponentStepError(
                detail or "Component host closed stdout unexpectedly."
            )
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            await self._kill()
            raise ComponentStepError("Component host returned malformed JSON.") from exc
        if not isinstance(message, dict):
            await self._kill()
            raise ComponentStepError("Component host returned a non-object JSON line.")
        return message

    async def _exchange(self, payload: dict[str, Any]) -> dict[str, Any]:
        if (
            self._process is None
            or self._process.stdin is None
            or self._process.stdout is None
        ):
            raise ComponentStepError("Component graph runner is not started.")
        await self._write_line(payload)
        calls = 0
        while True:
            message = await self._read_message()
            if "call" in message:
                calls += 1
                if calls > MAX_HOST_CALLS_PER_STEP:
                    reply: dict[str, Any] = {
                        "ok": False,
                        "error": (
                            f"Tick exceeded {MAX_HOST_CALLS_PER_STEP} host model calls."
                        ),
                        "retryable": False,
                    }
                elif self._host_call_handler is None:
                    reply = {
                        "ok": False,
                        "error": (
                            "Graph requested a host model call, but no inference "
                            "handler is configured."
                        ),
                        "retryable": False,
                    }
                else:
                    reply = await asyncio.to_thread(self._host_call_handler, message)
                    if reply.get("ok"):
                        self.waiting_for_model = None
                    elif reply.get("retryable"):
                        model = message.get("model")
                        self.waiting_for_model = (
                            model if isinstance(model, str) and model else "forecast"
                        )
                await self._write_line(reply)
                continue
            if isinstance(failure := message.get("failure"), dict):
                await self._kill()
                raise ComponentStepError(
                    str(failure.get("reason") or "Component step failed."),
                    node=failure.get("node"),
                    instance=failure.get("instance"),
                    tick=failure.get("tick"),
                    time=failure.get("time"),
                )
            return message

    async def step(
        self, time_ms: int, inputs: Mapping[str, Sequence[float | None]]
    ) -> dict[str, Any]:
        """Step the warm graph on one tick, applying hold-last stale rules."""
        aligned = self._align(time_ms, inputs)
        return await self._exchange({"time": time_ms, "inputs": aligned})

    async def snapshot(self) -> dict[str, Any]:
        """Capture every instance's snapshot as a keyframe JSON object."""
        response = await self._exchange({"command": "snapshot"})
        snapshot = response.get("snapshot")
        if not isinstance(snapshot, dict):
            raise ComponentStepError("Component host returned no snapshot object.")
        return snapshot

    async def close(self) -> None:
        if self._process is None:
            await self._stop_stderr_task()
            return
        process = self._process
        self._process = None
        if process.returncode is None and process.stdin is not None:
            with contextlib.suppress(OSError):
                process.stdin.write(b'{"command":"quit"}\n')
                await process.stdin.drain()
                process.stdin.close()
        try:
            async with asyncio.timeout(self._timeout_seconds):
                await process.wait()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        finally:
            await self._stop_stderr_task()
