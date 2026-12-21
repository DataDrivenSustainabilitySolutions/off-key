"""Unit tests for RADAR's ComponentGraphRunner using a stub stream host."""

import sys
from pathlib import Path

import pytest
from off_key_radar.component_runner import ComponentGraphRunner, ComponentStepError

STUB_HOST = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("command") == "quit":
        break
    if msg.get("command") == "snapshot":
        snap = {"snapshot": {"tick": 1, "time": 1000, "nodes": {}}}
        print(json.dumps(snap), flush=True)
        continue
    if msg.get("time") == -1:
        fail = {"node": "rule", "instance": 0, "tick": 1, "time": -1, "reason": "boom"}
        print(json.dumps({"failure": fail}), flush=True)
        sys.exit(1)
    if msg.get("time") == -2:
        import time
        time.sleep(5)
        continue
    print(json.dumps({"time": msg["time"], "ports": msg["inputs"]}), flush=True)
"""


def _runner(
    tmp_path: Path,
    *,
    max_stale_ms: int | None = None,
    timeout_seconds: float = 5.0,
) -> ComponentGraphRunner:
    script = tmp_path / "stub_host.py"
    script.write_text(STUB_HOST)
    return ComponentGraphRunner(
        command=[sys.executable, str(script)],
        graph_path=tmp_path / "graph.json",
        library_dir=tmp_path / "dist",
        max_stale_ms=max_stale_ms,
        timeout_seconds=timeout_seconds,
    )


async def test_runner_holds_latest_values_until_stale_then_recovers(tmp_path):
    runner = _runner(tmp_path, max_stale_ms=2000)
    await runner.start()
    try:
        r1 = await runner.step(1000, {"a": [1.0], "b": [None]})
        assert r1["ports"] == {"a": [1.0], "b": [None]}
        r2 = await runner.step(2000, {"b": [2.0]})
        assert r2["ports"] == {"a": [1.0], "b": [2.0]}
        r3 = await runner.step(4000, {"b": [4.0]})
        assert r3["ports"] == {"b": [4.0]}
        r4 = await runner.step(5000, {"a": [5.0]})
        assert r4["ports"] == {"a": [5.0], "b": [4.0]}
        snap = await runner.snapshot()
        assert snap["tick"] == 1
    finally:
        await runner.close()


async def test_runner_holds_multi_lane_inputs_independently(tmp_path):
    runner = _runner(tmp_path, max_stale_ms=2000)
    await runner.start()
    try:
        r1 = await runner.step(1000, {"pair": [10.0, 20.0]})
        assert r1["ports"] == {"pair": [10.0, 20.0]}
        r2 = await runner.step(2000, {"pair": [11.0, None]})
        assert r2["ports"] == {"pair": [11.0, 20.0]}
        r3 = await runner.step(3500, {"pair": [12.0, None]})
        assert r3["ports"] == {"pair": [12.0, None]}
    finally:
        await runner.close()


async def test_runner_kills_process_and_raises_step_error_on_timeout(tmp_path):
    runner = _runner(tmp_path, timeout_seconds=0.1)
    await runner.start()
    try:
        with pytest.raises(ComponentStepError, match="timed out"):
            await runner.step(-2, {"a": [1.0]})
        with pytest.raises(ComponentStepError, match="not started"):
            await runner.step(1000, {"a": [1.0]})
    finally:
        await runner.close()


async def test_runner_raises_component_step_error_on_failure_line(tmp_path):
    runner = _runner(tmp_path)
    await runner.start()
    try:
        with pytest.raises(ComponentStepError, match="boom") as exc_info:
            await runner.step(-1, {"a": [1.0]})
        assert exc_info.value.node == "rule"
        assert exc_info.value.tick == 1
        assert runner._process is None
    finally:
        await runner.close()


async def test_runner_handles_snapshots_exceeding_64kib_stdout_line(tmp_path):
    large_host = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("command") == "quit":
        break
    if msg.get("command") == "snapshot":
        blob = "A" * (128 * 1024)
        payload = {"snapshot": {"tick": 1, "nodes": {"big": [blob]}}}
        print(json.dumps(payload), flush=True)
        continue
    print(json.dumps({"time": msg["time"], "ports": msg["inputs"]}), flush=True)
"""
    script = tmp_path / "large_host.py"
    script.write_text(large_host, encoding="utf-8")
    runner = ComponentGraphRunner(
        command=[sys.executable, str(script)],
        graph_path=tmp_path / "graph.json",
        library_dir=tmp_path / "dist",
    )
    await runner.start()
    try:
        snap = await runner.snapshot()
        assert len(snap["nodes"]["big"][0]) == 128 * 1024
    finally:
        await runner.close()


async def test_runner_drains_large_stderr_without_deadlocking(tmp_path):
    noisy_host = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("command") == "quit":
        break
    sys.stderr.write("W" * (128 * 1024) + "\n")
    sys.stderr.flush()
    print(json.dumps({"time": msg["time"], "ports": msg["inputs"]}), flush=True)
"""
    script = tmp_path / "noisy_host.py"
    script.write_text(noisy_host, encoding="utf-8")
    runner = ComponentGraphRunner(
        command=[sys.executable, str(script)],
        graph_path=tmp_path / "graph.json",
        library_dir=tmp_path / "dist",
        timeout_seconds=2.0,
    )
    await runner.start()
    try:
        res = await runner.step(1000, {"a": [1.0]})
        assert res["ports"] == {"a": [1.0]}
    finally:
        await runner.close()


def test_runner_rejects_negative_max_stale(tmp_path):
    with pytest.raises(ValueError, match="max_stale_ms"):
        _runner(tmp_path, max_stale_ms=-5)
