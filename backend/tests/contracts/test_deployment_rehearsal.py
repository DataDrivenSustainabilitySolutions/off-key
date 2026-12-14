"""Keep real user/configuration/data/monitor state across a production redeploy.

The volume cutover runs the actual Ansible backup and TimescaleDB restore tasks.
The next identical deployment checks that retries do not duplicate workers.
The stack is fresh, so the test first creates the state it expects back.
"""

import json
import os
import subprocess
import time
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from paho.mqtt import publish
from paho.mqtt.client import CallbackAPIVersion
from paho.mqtt.client import Client as MQTTClient

from tests.support.deployment import bare_template, wait_until_service_accepts_data
from tests.support.integration_catalogue import (
    add_recorded_entity,
    remove_recorded_entity,
)
from tests.support.restorable_state import MAIL_SINK, create_restorable_state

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


# What a detector setting means to a saved monitor. Its label, help and where an
# editor shows it are presentation, and an older binary may word them otherwise.
# A listing may leave out a key at its empty value; it reads as that value.
SETTING_CONTRACT = {
    "name": None,
    "type": None,
    "default": None,
    "required": False,
    "has_default": False,
    "minimum": None,
    "maximum": None,
    "exclusive_minimum": None,
    "exclusive_maximum": None,
    "options": None,
    "nullable": False,
    "discriminator": None,
}


def setting_contract(fields):
    """Detector settings without their presentation, for comparing releases."""
    return [
        {
            **{key: field.get(key, empty) for key, empty in SETTING_CONTRACT.items()},
            "fields": setting_contract(field.get("fields") or []),
            "variants": {
                choice: setting_contract(variant)
                for choice, variant in (field.get("variants") or {}).items()
            },
        }
        for field in fields
    ]


def detector_settings(client):
    return {
        name: setting_contract(model["fields"])
        for name, model in get_json(client, "/v1/detectors").items()
    }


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


def wait_for_activation(client, identifier):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        progress = get_json(client, f"/v1/pipeline-activations/{identifier}")
        if progress["phase"] == "succeeded":
            return progress
        if progress["phase"] in {"failed", "cancelled"}:
            pytest.fail(f"Graph activation did not succeed: {progress}")
        time.sleep(1)
    pytest.fail(f"Graph activation did not finish within 180 seconds: {progress}")


def graph_definition(catalog):
    definition = bare_template(catalog)
    definition["input_slots"] = [
        {"id": "processed", "label": "Processed current"},
        {"id": "raw", "label": "Raw temperature"},
    ]
    definition["nodes"][1]["params"] = {
        "n_trees": 4,
        "max_leaf_samples": 3,
        "window_size": 128,
        "seed": 42,
    }
    definition["nodes"][1:1] = [
        {
            "id": "selected",
            "kind": "transform",
            "component": "features.select",
            "params": {"features": ["processed"]},
        },
        {"id": "scaled", "kind": "transform", "component": "adaptive.standard_scaler"},
        {
            "id": "raw",
            "kind": "transform",
            "component": "features.select",
            "params": {"features": ["raw"]},
        },
        {"id": "joined", "kind": "merge", "component": "features.merge"},
    ]
    definition["edges"] = [
        {"source": source, "target": target, "order": order}
        for source, target, order in (
            ("input", "selected", 0),
            ("selected", "scaled", 0),
            ("input", "raw", 0),
            ("scaled", "joined", 0),
            ("raw", "joined", 1),
            ("joined", "detector", 0),
            ("detector", "calibrate", 0),
            ("calibrate", "policy", 0),
            ("policy", "output", 0),
        )
    ]
    definition["settings"].update(training_window_size=4, calibration_window_size=2)
    return definition


@dataclass
class SavedGraph:
    display_name: str
    design: dict
    revision: dict
    initial_run: dict
    layout: dict
    activation_id: str
    run_ids: list[str]
    service_ids: list[str]
    releases: int = 0


def exercise_graph(client, entity, service_id, run_id, batch):
    """Send real source data and await one coherent operational observation."""
    wait_until_service_accepts_data(client, service_id)
    publisher = MQTTClient(
        CallbackAPIVersion.VERSION2, client_id=f"rehearsal-graph-{service_id}"
    )
    publisher.connect(
        os.getenv("E2E_SOURCE_MQTT_HOST", "localhost"),
        int(os.getenv("E2E_SOURCE_MQTT_PORT", "1884")),
    )
    publisher.loop_start()

    def publish_frame(index):
        for key, value in (
            ("current", 1.0 + batch + index / 100),
            ("temperature", 20.0 + batch + index / 100),
        ):
            message = publisher.publish(entity.topics[key], str(value), qos=1)
            message.wait_for_publish(timeout=5)
            assert message.is_published()

    try:
        # Pace the frames across several diagnostic sampling intervals.
        for index in range(30):
            publish_frame(index)
            time.sleep(0.1)
        deadline = time.monotonic() + 120
        state = None
        while time.monotonic() < deadline:
            state = get_json(client, f"/v1/monitors/{service_id}/pipeline/state")
            if state:
                assert state["run_id"] == run_id
                assert state["phase"] != "failed", state
                learning = state.get("adaptive_learning", {})
                observation = state.get("observation")
                # Each log read refreshes the observation, so a score-ready sample
                # can appear before the run has learned from every paced frame;
                # wait for enough of them instead of judging the first sample.
                # A restored run replays readings from before the release first;
                # judge the first observation of this batch.
                if (
                    learning.get("state") == "operational"
                    and learning.get("model_updates", 0) >= 8
                    and observation is not None
                    and observation["sequence_number"] >= 8
                    and observation["passes"]["score"]["detector"]["state"] == "ready"
                    and observation["passes"]["score"]["input"]["output"]["processed"]
                    >= 1.0 + batch
                ):
                    assert learning["ready"]
                    assert state["sequence_number"] >= observation["sequence_number"]
                    assert state["nodes"]["detector"]["score_count"] > 0
                    assert len(observation["input_timestamps"]) == 2
                    score = observation["passes"]["score"]
                    assert (
                        1.0 + batch
                        <= score["input"]["output"]["processed"]
                        <= (1.29 + batch)
                    )
                    assert (
                        20.0 + batch
                        <= score["input"]["output"]["raw"]
                        <= (20.29 + batch)
                    )
                    assert score["detector"]["input"] == score["joined"]["output"]
                    assert set(score["detector"]["input"]) == {"processed", "raw"}
                    assert (
                        score["detector"]["input"]["raw"]
                        == score["raw"]["output"]["raw"]
                        == score["input"]["output"]["raw"]
                    )
                    return
            # A frame per wait gives the restored graph a fresh step to score.
            publish_frame(29)
            time.sleep(1)
    finally:
        publisher.disconnect()
        publisher.loop_stop()
    pytest.fail(f"Restored graph did not process coherent source data: {state}")


def create_saved_graph(client, entity):
    catalog = get_json(client, "/v1/pipeline-components")
    assert catalog["authoring_enabled"]
    definition = graph_definition(catalog)
    layout = {
        "nodes": {
            node["id"]: {"x": index * 225 + 17, "y": index % 2 * 125 + 31}
            for index, node in enumerate(definition["nodes"])
        },
        "viewport": {"x": 23, "y": 47, "zoom": 0.8},
    }
    display_name = "Saved graph " + entity.device_id
    created = client.post(
        "/v1/pipelines",
        json={"name": display_name, "definition": definition, "layout": layout},
    )
    created.raise_for_status()
    design = created.json()
    published = client.post(
        f"/v1/pipelines/{design['id']}/revisions",
        json={"expected_version": design["version"]},
    )
    published.raise_for_status()
    revision = published.json()
    activated = client.post(
        "/v1/pipeline-activations",
        json={
            "revision_id": revision["id"],
            "bindings": dict(
                zip(("processed", "raw"), entity.reading_ids, strict=True)
            ),
            "display_name": display_name,
            "idempotency_key": "rehearsal-" + entity.device_id,
        },
    )
    activated.raise_for_status()
    activation = wait_for_activation(client, activated.json()["id"])
    exercise_graph(
        client, entity, activation["monitor_id"], activation["run_id"], batch=0
    )
    view = get_json(client, f"/v1/monitors/{activation['monitor_id']}/pipeline")
    assert {
        item["slot_id"]: item["reading_id"]
        for item in view["run"]["execution"]["bindings"]
    } == dict(zip(("processed", "raw"), entity.reading_ids, strict=True))
    # How TACTIC records a bound reading stays inside; the run names readings only.
    assert all(
        set(item) <= {"slot_id", "reading_id", "unit"}
        for item in view["run"]["execution"]["bindings"]
    )
    # A per-run arrangement is independent from the published design layout.
    changed_layout = deepcopy(view["layout"])
    changed_layout["nodes"]["joined"]["x"] += 83
    arranged = client.put(
        f"/v1/monitors/{activation['monitor_id']}/pipeline/layout", json=changed_layout
    )
    arranged.raise_for_status()
    return SavedGraph(
        display_name=display_name,
        design=get_json(client, f"/v1/pipelines/{design['id']}"),
        revision=revision,
        initial_run=view["run"],
        layout=arranged.json(),
        activation_id=activation["id"],
        run_ids=[view["run"]["id"]],
        service_ids=[activation["monitor_id"]],
    )


def assert_one_graph_workload(saved, expected_image):
    """Exactly one current workload row runs the graph, pinned to this release."""
    postgres = subprocess.run(
        [
            "docker",
            "ps",
            "--quiet",
            "--filter",
            f"label=com.docker.swarm.service.name={REHEARSAL_STACK}_postgres",
            "--filter",
            "status=running",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.split()
    assert len(postgres) == 1, "Expected one running database container"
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
                postgres[0],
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
    matches = [row for row in rows if row["service"] in saved.service_ids]
    assert len(matches) == 1, "Retired graph workers survived deployment"
    (current,) = matches
    assert current["runtime"].split("@")[-1] == expected_image.split("@")[-1]
    assert (current["state"], current["desired"]) == ("running", "run")


def assert_graph_restored(client, entity, saved, workers, release):
    assert not get_json(client, "/v1/pipeline-components")["authoring_enabled"]
    matches = [item for item in workers if item["display_name"] == saved.display_name]
    assert len(matches) == 1
    service_id = matches[0]["id"]
    # A release restarts the same monitor and run, resuming what it learned.
    assert service_id == saved.service_ids[-1]
    view = get_json(client, f"/v1/monitors/{service_id}/pipeline")
    run = view["run"]
    assert run["status"] == "running" and run["ended_at"] is None
    assert run["id"] == saved.run_ids[-1]
    started = [
        event
        for event in get_json(client, f"/v1/monitors/{service_id}/pipeline/timeline")[
            "events"
        ]
        if event["kind"] == "runtime_started"
    ]
    latest = max(started, key=lambda event: event["occurred_at"])
    assert latest["detail"]["restored_from_checkpoint"] is True, latest
    assert view["layout"] == saved.layout
    assert view["definition"] == saved.revision["definition"]
    assert run["binding_metadata"] == saved.initial_run["binding_metadata"]
    assert (
        run["execution"]["fingerprint"] == saved.initial_run["execution"]["fingerprint"]
    )
    saved.releases += 1
    exercise_graph(client, entity, service_id, run["id"], batch=saved.releases)
    assert [item["id"] for item in view["history"]] == list(reversed(saved.run_ids))
    for ancestor in view["history"]:
        assert ancestor["revision_id"] == saved.revision["id"]
        retained = get_json(client, f"/v1/monitors/{ancestor['monitor_id']}/pipeline")[
            "run"
        ]
        assert retained["id"] == ancestor["id"]
        assert (
            retained["execution"]["bindings"]
            == saved.initial_run["execution"]["bindings"]
        )
    assert get_json(client, f"/v1/pipelines/{saved.design['id']}") == saved.design
    assert (
        get_json(
            client,
            f"/v1/pipelines/{saved.design['id']}/revisions/{saved.revision['id']}",
        )
        == saved.revision
    )
    assert_one_graph_workload(saved, release["images"]["mqtt_radar"])


def test_redeploy_restores_state_and_resumes_once():
    directory = Path(os.environ["OFFKEY_REHEARSAL_DIR"])
    root = Path(__file__).resolve().parents[3]
    headers = {"Authorization": f"Bearer {os.environ['E2E_AUTH_TOKEN']}"}
    gateway = os.getenv("E2E_GATEWAY_URL", "http://localhost:8000")
    with (
        httpx.Client(base_url=gateway, headers=headers, timeout=210) as client,
        httpx.Client(base_url=gateway, timeout=210) as guest,
        httpx.Client(base_url=MAIL_SINK, timeout=30) as mail,
    ):
        refresh_authentication(client)
        member = get_json(client, "/v1/me")
        discovery_fields = detector_settings(client)
        assert all(discovery_fields.values())
        entity = add_recorded_entity(
            client, label="Rehearsal entity", keys=("temperature",)
        )
        graph_entity = add_recorded_entity(
            client, label="Rehearsal graph entity", keys=("current", "temperature")
        )
        # A second member, their session, an invitation, favourites, alarms, a
        # group and recorded history: every redeployment must hand all of it back.
        restorable = create_restorable_state(client, guest, mail)
        snapshot = get_json(client, "/v1/catalogue")
        revisions = get_json(client, "/v1/catalogue/revisions")
        topic = entity.topics["temperature"]
        graph = None
        completed = False
        try:
            graph = create_saved_graph(client, graph_entity)
            publish.single(topic, "23.5", hostname="localhost", port=1884, qos=1)
            saved_data = wait_for_measurement(client, entity, 23.5)
            started = client.post(
                "/v1/monitors",
                json={
                    "display_name": "Saved monitoring service",
                    "reading_ids": list(entity.reading_ids),
                    "monitoring": {
                        "strategy": "static_baseline",
                        "model_type": "pyod_iforest",
                    },
                },
            )
            started.raise_for_status()
            wait_until_service_accepts_data(
                client,
                started.json()["monitor_id"],
                activation_id=started.json()["activation_id"],
            )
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
                assert detector_settings(client) == discovery_fields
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
                monitors = client.get("/v1/monitors", params={"active": "true"})
                monitors.raise_for_status()
                workers = [
                    item
                    for item in monitors.json()
                    if item["display_name"] == "Saved monitoring service"
                ]
                assert len(workers) == 1
                assert workers[0]["display_name"] == "Saved monitoring service"
                wait_until_service_accepts_data(client, workers[0]["id"])
                assert_graph_restored(
                    client, graph_entity, graph, monitors.json(), current_release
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
                    "revision_id": graph.revision["id"],
                    "run_id": graph.run_ids[-1],
                    "history_run_ids": graph.run_ids,
                    "binding_fingerprint": graph.initial_run["execution"][
                        "fingerprint"
                    ],
                    "layout_preserved": True,
                    "binding_metadata_preserved": True,
                    "coherent_score_observed": True,
                    "one_owned_worker": True,
                    "authoring_enabled": False,
                    "discovery_fields_preserved": True,
                }
                evidence_path.write_text(json.dumps(evidence, indent=2))
            assert list((directory / "backups/postgres").glob("*/*.dump"))
            restorable.accept_invitation()
            publish.single(topic, "24.5", hostname="localhost", port=1884, qos=1)
            wait_for_measurement(client, entity, 24.5)
            completed = True
        finally:
            # Preserve failed cutovers and activation state for diagnostics.
            # Workflow cleanup always removes the disposable production stack.
            if (
                completed
                and not (directory / "stack/release-maintenance.json").exists()
            ):
                monitors = client.get("/v1/monitors").json()
                for worker in monitors:
                    if worker["display_name"] == "Saved monitoring service" or (
                        graph is not None
                        and worker["display_name"] == graph.display_name
                    ):
                        client.delete(f"/v1/monitors/{worker['id']}").raise_for_status()
                # Incomplete graph activation retains its inputs until the
                # workflow's production-stack cleanup, preserving its error.
                if graph is not None:
                    remove_recorded_entity(client, graph_entity)
                remove_recorded_entity(client, entity)
                restorable.remove()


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
            "/v1/monitors",
            json={
                "display_name": "Unchanged static release monitor",
                "reading_ids": list(entity.reading_ids),
                "monitoring": {
                    "strategy": "static_baseline",
                    "model_type": "pyod_iforest",
                },
            },
        )
        started.raise_for_status()
        monitor = started.json()
        wait_until_service_accepts_data(
            client, monitor["monitor_id"], activation_id=monitor["activation_id"]
        )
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
