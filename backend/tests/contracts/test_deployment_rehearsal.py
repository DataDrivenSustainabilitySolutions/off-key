"""Keep real user/configuration/data/monitor state across a production redeploy.

The volume cutover runs the actual Ansible backup and TimescaleDB restore tasks.
The next identical deployment checks that retries do not duplicate workers.
The stack is fresh, so the test first creates the state it expects back.
"""

import hashlib
import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from paho.mqtt import publish
from paho.mqtt.client import CallbackAPIVersion
from paho.mqtt.client import Client as MQTTClient

from tests.contracts.composer import composer_digest
from tests.support.deployment import wait_until_service_accepts_data
from tests.support.integration_catalogue import (
    add_recorded_entity,
    remove_recorded_entity,
)
from tests.support.restorable_state import (
    MAIL_SINK,
    SESSION_COOKIE,
    create_restorable_state,
    session_headers,
)

# The stack name infra/tests/swarm_smoke.py deploys the rehearsal under.
REHEARSAL_STACK = "offkey-smoke"

pytestmark = [
    pytest.mark.deployment,
    pytest.mark.skipif(
        os.getenv("OFFKEY_DEPLOYMENT_REHEARSAL") != "1",
        reason="requires the disposable production Swarm rehearsal",
    ),
]


def get_measurements(client, entity, key="temperature"):
    return client.get(f"/v1/readings/{entity.readings[key]}/measurements")


def wait_for_measurement(client, entity, value):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        response = get_measurements(client, entity)
        response.raise_for_status()
        points = response.json()
        if any(point["value"] == value for point in points):
            return points
        time.sleep(1)
    pytest.fail(f"Measurement {value} did not reach persistent storage")


def get_json(client, path, **kwargs):
    response = client.get(path, **kwargs)
    response.raise_for_status()
    return response.json()


def refresh_authentication(client):
    # The production browser setup creates this disposable operator account.
    # A redeployment can outlive its original JWT even though the member persists.
    response = client.post(
        "/v1/auth/login",
        json={
            "email": os.getenv("SUPERUSER_MAIL", "admin@example.com"),
            "password": os.getenv("E2E_AUTH_PASSWORD", "PlaywrightPass123!"),
        },
    )
    response.raise_for_status()
    client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"


def _running_service_container(
    service_suffix: str, *, allow_multiple: bool = False
) -> str:
    containers = subprocess.run(
        [
            "docker",
            "ps",
            "--quiet",
            "--filter",
            f"label=com.docker.swarm.service.name={REHEARSAL_STACK}_{service_suffix}",
            "--filter",
            "status=running",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.split()
    if allow_multiple:
        assert containers, f"Expected at least one running {service_suffix} container"
    else:
        assert len(containers) == 1, f"Expected one running {service_suffix} container"
    return containers[0]


def seed_builtin_zscore_component(member_id: int, digest: str) -> str:
    """Keep the running monitor's artifact in Postgres for backup and restore."""
    radar = _running_service_container("mqtt-radar", allow_multiple=True)
    wasm_bytes = subprocess.run(
        [
            "docker",
            "exec",
            radar,
            "cat",
            "/usr/local/share/aberration/components/zscore-rule.wasm",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout
    assert wasm_bytes, "Built-in zscore-rule.wasm is missing in RADAR image"
    assert f"sha256:{hashlib.sha256(wasm_bytes).hexdigest()}" == digest
    hex_wasm = wasm_bytes.hex()
    component_id = "rehearsal-zscore-rule-v1"
    postgres = _running_service_container("postgres")
    sql = (
        "INSERT INTO library_components "
        "(id, name, version, source, member_id, written_by, author_name, "
        "stage, build_state, role, wasm, wasm_digest) "
        f"VALUES ('{component_id}', 'zscore-rule', 1, '// built-in zscore-rule', "
        f"{member_id}, 'member', 'Rehearsal Operator', 'live', 'built', 'rule', "
        f"decode('{hex_wasm}', 'hex'), '{digest}') "
        "ON CONFLICT (name, version) DO UPDATE SET "
        "stage = 'live', build_state = 'built', "
        "wasm = EXCLUDED.wasm, wasm_digest = EXCLUDED.wasm_digest "
        "RETURNING id;"
    )
    return (
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                postgres,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-tAq",
            ],
            input=sql,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        .stdout.splitlines()[0]
        .strip()
    )


def component_graph_payload(
    display_name: str,
    reading_id: str,
    digest: str,
    *,
    shadow: bool = False,
) -> dict:
    return {
        "display_name": display_name,
        "shadow": shadow,
        "graph": {
            "format": "aberration.graph/1",
            "title": display_name,
            "inputs": [
                {
                    "id": "x",
                    "reading": {
                        "source": "rehearsal",
                        "entity": reading_id,
                        "field": "temperature",
                    },
                }
            ],
            "nodes": [
                {
                    "id": "spike",
                    "component": "zscore-rule@0.1.0",
                    "digest": digest,
                    "settings": {"size": 5, "threshold": 3.0, "direction": "both"},
                }
            ],
            "wires": [{"from": "x", "to": "spike.x"}],
        },
        "bindings": {"x": [reading_id]},
    }


@dataclass
class SavedGraphMonitor:
    monitor_id: str
    display_name: str
    component_id: str
    digest: str
    evidence_count: int = 0
    releases: int = 0


def _dump_radar_diagnostics() -> str:
    parts: list[str] = []
    try:
        postgres = _running_service_container("postgres")
        rows = subprocess.run(
            [
                "docker",
                "exec",
                postgres,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-c",
                "SELECT id, state, desired, runtime, attempts, exit_code, detail "
                "FROM radar_workloads ORDER BY created_at DESC LIMIT 10;",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        parts.append("radar_workloads:\n" + rows.stdout + rows.stderr)
    except Exception as exc:
        parts.append(f"radar_workloads query failed: {exc}")
    logs = subprocess.run(
        [
            "docker",
            "service",
            "logs",
            "--tail",
            "80",
            f"{REHEARSAL_STACK}_mqtt-radar",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    parts.append("mqtt-radar logs:\n" + logs.stdout + logs.stderr)
    return "\n".join(parts)


def wait_for_rehearsal_monitor(client, monitor_id: str) -> None:
    try:
        wait_until_service_accepts_data(client, monitor_id)
    except BaseException as exc:
        pytest.fail(f"{exc}\n\n{_dump_radar_diagnostics()}")


def exercise_component_graph(client, entity, saved: SavedGraphMonitor, batch: int):
    """Send real MQTT telemetry and wait for fresh component_graph evidence."""
    wait_for_rehearsal_monitor(client, saved.monitor_id)
    publisher = MQTTClient(
        CallbackAPIVersion.VERSION2, client_id=f"rehearsal-graph-{saved.monitor_id}"
    )
    publisher.connect(
        os.getenv("E2E_SOURCE_MQTT_HOST", "localhost"),
        int(os.getenv("E2E_SOURCE_MQTT_PORT", "1884")),
    )
    publisher.loop_start()

    last_value = 0.0

    def publish_value(value: float) -> None:
        nonlocal last_value
        last_value = value
        message = publisher.publish(entity.topics["temperature"], str(value), qos=1)
        message.wait_for_publish(timeout=5)
        assert message.is_published()

    try:
        base = 20.0 + batch * 0.5
        for index in range(10):
            publish_value(base + (index % 3) * 0.05)
            time.sleep(0.1)
        publish_value(base + 40.0)
        deadline = time.monotonic() + 120
        rows: list[dict] = []
        retries = 0
        while time.monotonic() < deadline:
            rows = get_json(
                client,
                "/v1/evidence/chart",
                params={
                    "reading_id": entity.readings["temperature"],
                    "monitor_id": saved.monitor_id,
                },
            )
            if len(rows) > saved.evidence_count and any(
                row.get("strategy") == "component_graph" for row in rows
            ):
                saved.evidence_count = len(rows)
                return last_value
            retries += 1
            publish_value(round(base + 0.02 + retries * 0.001, 4))
            time.sleep(1)
    finally:
        publisher.disconnect()
        publisher.loop_stop()
    pytest.fail(
        f"Component-graph monitor {saved.monitor_id} did not emit fresh evidence "
        f"(previous={saved.evidence_count}, current={len(rows)})"
    )


def assert_one_graph_workload(monitor_id: str, expected_image: str):
    """Exactly one current workload row runs the monitor, pinned to this release."""
    postgres = _running_service_container("postgres")
    query = (
        "SELECT coalesce(json_agg(json_build_object("
        "'service', labels->>'radar_service_id', 'runtime', runtime, "
        "'state', state, 'desired', desired)), '[]') "
        "FROM radar_workloads WHERE kind = 'monitor'"
    )
    rows = json.loads(
        subprocess.run(
            [
                "docker",
                "exec",
                postgres,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-tAc",
                query,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    )
    assert rows, "The production graph has no RADAR workload"
    matches = [row for row in rows if row["service"] == monitor_id]
    assert len(matches) == 1, f"Expected one workload for {monitor_id}, got {matches}"
    (current,) = matches
    assert current["runtime"].split("@")[-1] == expected_image.split("@")[-1]
    assert (current["state"], current["desired"]) == ("running", "run")


def test_redeploy_restores_state_and_resumes_once():
    directory = Path(os.environ["OFFKEY_REHEARSAL_DIR"])
    root = Path(__file__).resolve().parents[3]
    state = json.loads((root / "frontend/playwright/.auth/user.json").read_text())
    cookies = {cookie["name"]: cookie["value"] for cookie in state["cookies"]}
    gateway = os.getenv("E2E_GATEWAY_URL", "http://localhost:8000")
    with (
        httpx.Client(base_url=gateway, timeout=210) as client,
        httpx.Client(base_url=gateway, timeout=210) as guest,
        httpx.Client(base_url=MAIL_SINK, timeout=30) as mail,
    ):
        client.headers.update(session_headers(client, cookies[SESSION_COOKIE]))
        member = get_json(client, "/v1/me")
        entity = add_recorded_entity(
            client, label="Rehearsal entity", keys=("temperature",)
        )
        # A second member, their session, an invitation, favourites, alarms, a
        # group and recorded history: every redeployment must hand all of it back.
        restorable = create_restorable_state(client, guest, mail)
        snapshot = get_json(client, "/v1/catalogue")
        revisions = get_json(client, "/v1/catalogue/revisions")
        topic = entity.topics["temperature"]
        saved: SavedGraphMonitor | None = None
        completed = False
        try:
            digest = composer_digest("zscore-rule@0.1.0")
            display_name = "Saved component graph " + entity.device_id
            started = client.post(
                "/v1/monitors/component-graph",
                json=component_graph_payload(
                    display_name, entity.readings["temperature"], digest
                ),
            )
            started.raise_for_status()
            started_body = started.json()
            wait_for_rehearsal_monitor(client, started_body["monitor_id"])
            component_id = seed_builtin_zscore_component(member["id"], digest)
            saved = SavedGraphMonitor(
                monitor_id=started_body["monitor_id"],
                display_name=display_name,
                component_id=component_id,
                digest=digest,
            )
            exercise_component_graph(client, entity, saved, batch=0)
            publish.single(topic, "23.5", hostname="localhost", port=1884, qos=1)
            saved_data = wait_for_measurement(client, entity, 23.5)

            current_release = json.loads(
                (directory / "production-release.json").read_text()
            )["release"]
            # Restore the backup onto the current release, then redeploy it again.
            for restore in (True, False):
                command = [
                    "uv",
                    "run",
                    "--frozen",
                    "--project",
                    str(root / "infra"),
                    "python",
                    str(root / "infra/tests/swarm_smoke.py"),
                    "redeploy",
                    "--directory",
                    str(directory),
                ]
                if restore:
                    command.append("--restore")
                subprocess.run(command, cwd=root, check=True, timeout=1200)
                refresh_authentication(client)
                assert get_json(client, "/v1/me") == member
                current = client.get("/v1/catalogue").json()
                assert current["revision"] == snapshot["revision"]
                assert current["document"] == snapshot["document"]
                assert current["runtime"]["bindings"] == snapshot["runtime"]["bindings"]
                assert (
                    current["runtime"]["collection_revision"]
                    == snapshot["runtime"]["collection_revision"]
                )
                assert get_json(client, "/v1/catalogue/revisions") == revisions
                restorable.assert_restored()
                assert get_measurements(client, entity).json() == saved_data
                components = get_json(client, "/v1/components")
                assert any(
                    item["id"] == saved.component_id
                    and item["wasm_digest"] == saved.digest
                    for item in components
                )
                monitors = client.get("/v1/monitors", params={"active": "true"})
                monitors.raise_for_status()
                workers = [
                    item
                    for item in monitors.json()
                    if item["display_name"] == saved.display_name
                ]
                assert len(workers) == 1
                assert workers[0]["id"] == saved.monitor_id
                saved.releases += 1
                last_value = exercise_component_graph(
                    client, entity, saved, batch=saved.releases
                )
                saved_data = wait_for_measurement(client, entity, last_value)
                assert_one_graph_workload(
                    saved.monitor_id, current_release["images"]["mqtt_radar"]
                )
                record = json.loads((directory / "stack/release.json").read_text())
                assert (
                    record["application_revision"]
                    == current_release["application_revision"]
                )
                assert not (directory / "stack/release-maintenance.json").exists()
                evidence_path = directory / "redeploy-evidence.json"
                evidence = json.loads(evidence_path.read_text())
                evidence["cutovers"][-1]["graph"] = {
                    "monitor_id": saved.monitor_id,
                    "component_id": saved.component_id,
                    "digest": saved.digest,
                    "evidence_count": saved.evidence_count,
                    "coherent_score_observed": True,
                    "one_owned_worker": True,
                }
                evidence_path.write_text(json.dumps(evidence, indent=2))
            assert list((directory / "backups/postgres").glob("*/*.dump"))
            restorable.accept_invitation()
            publish.single(topic, "24.5", hostname="localhost", port=1884, qos=1)
            wait_for_measurement(client, entity, 24.5)
            completed = True
        finally:
            # Preserve failed cutovers for diagnostics; workflow cleanup removes
            # the disposable production stack.
            if (
                completed
                and not (directory / "stack/release-maintenance.json").exists()
            ):
                if saved is not None:
                    client.delete(f"/v1/monitors/{saved.monitor_id}").raise_for_status()
                remove_recorded_entity(client, entity)
                restorable.remove()


@pytest.mark.static_cutover
def test_static_updates_preserve_backend_tasks_active_monitors_and_ingestion():
    directory = Path(os.environ["OFFKEY_REHEARSAL_DIR"])
    root = Path(__file__).resolve().parents[3]
    with httpx.Client(
        base_url=os.getenv("E2E_GATEWAY_URL", "http://localhost:8000"), timeout=210
    ) as client:
        refresh_authentication(client)
        entity = add_recorded_entity(
            client, label="Static cutover", keys=("temperature",)
        )
        started = client.post(
            "/v1/monitors/component-graph",
            json=component_graph_payload(
                "Unchanged static release monitor",
                entity.readings["temperature"],
                composer_digest("zscore-rule@0.1.0"),
                shadow=True,
            ),
        )
        started.raise_for_status()
        monitor = started.json()
        wait_until_service_accepts_data(client, monitor["monitor_id"])
        completed = False
        try:
            subprocess.run(
                [
                    "uv",
                    "run",
                    "--frozen",
                    "--project",
                    str(root / "infra"),
                    "python",
                    str(root / "infra/tests/static_smoke.py"),
                    "--directory",
                    str(directory),
                ],
                cwd=root,
                check=True,
                timeout=600,
            )
            wait_until_service_accepts_data(client, monitor["monitor_id"])
            publish.single(
                entity.topics["temperature"],
                "29.5",
                hostname="localhost",
                port=1884,
                qos=1,
            )
            wait_for_measurement(client, entity, 29.5)
            completed = True
        finally:
            if completed:
                client.delete(
                    f"/v1/monitors/{monitor['monitor_id']}"
                ).raise_for_status()
                remove_recorded_entity(client, entity)
