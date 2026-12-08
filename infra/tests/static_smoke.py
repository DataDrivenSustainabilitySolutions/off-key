"""Rehearse the frontend-only static cutover over a running production Swarm.

A disposable LABEL creates a distinct variant of the exact tested frontend image.
It is never published or included in production-release.json. Update to it and
back through the production tasks, proving backend tasks stay put.
"""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from rehearsal_releases import push_local, start_registry
from support import load_script, run
from swarm_smoke import STACK, deploy, ready

static = load_script("static_release")


def running_backends():
    names = run("docker", "service", "ls", "--format", "{{.Name}}").stdout.splitlines()
    return {
        name: {
            "spec": json.loads(run("docker", "service", "inspect", name).stdout)[0][
                "Spec"
            ],
            "tasks": run(
                "docker",
                "service",
                "ps",
                "--quiet",
                "--no-trunc",
                "--filter",
                "desired-state=running",
                name,
            ).stdout.splitlines(),
        }
        for name in names
        if name != f"{STACK}_frontend"
    }


def rehearse(directory):
    model_file = directory / "stack/deployment-model.json"
    original_model = json.loads(model_file.read_text())
    inputs_file = directory / "inputs.json"
    inputs = json.loads(inputs_file.read_text())
    original_release = inputs["release"]
    before = running_backends()
    start_registry()
    originals = {"frontend": original_release["images"]["frontend"]}
    tag = "localhost:5010/off-key-frontend:static-rehearsal"
    run(
        "docker",
        "build",
        "--tag",
        tag,
        "-",
        input=(
            f"FROM {originals['frontend']}\nLABEL off-key.ci.static-rehearsal=true\n"
        ),
        timeout=300,
    )
    variants = {"frontend": push_local(tag)}
    paths = ["frontend/src/static-rehearsal.tsx"]
    for images in (variants, originals):
        model = deepcopy(original_model)
        for name, image in images.items():
            model["services"][name]["image"] = image
        model_file.write_text(json.dumps(model))
        selected = static.decision(directory / "stack", STACK, paths)
        if selected != images:
            raise AssertionError(
                "The static cutover did not select only the changed static image"
            )
        release = deepcopy(original_release)
        release["images"].update(images)
        inputs_file.write_text(json.dumps(inputs | {"release": release}))
        deploy(
            directory,
            "static",
            release_static_only=True,
            static_source_diff={"stdout_lines": paths},
            static_previous={
                "stdout": json.loads((directory / "stack" / static.STATE).read_text())[
                    "revision"
                ]
            },
        )
        ready(directory)
        if running_backends() != before:
            raise AssertionError(
                "A static update changed a backend spec or replaced a running task"
            )
    inputs_file.write_text(json.dumps(inputs))
    (directory / "static-release-evidence.json").write_text(
        json.dumps(
            {
                "backend_specs_and_tasks_preserved": True,
                "services": sorted(before),
                "static_images_restored": originals,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    rehearse(parser.parse_args().directory)
