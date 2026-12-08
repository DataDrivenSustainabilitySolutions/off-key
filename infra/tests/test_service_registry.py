"""Every copy of the service-to-image map agrees.

pin_release.APPLICATION_IMAGES and rehearsal_releases.BUILDS are canonical;
the image workflow, both Compose files, dev/local/run.py and the docs follow.
"""

import json
import re
import tomllib
import unittest

import yaml
from rehearsal_releases import (
    BUILDS,
    MODEL_SERVICES,
    PACKAGE_NAMES,
)
from support import ROOT, load_script
from test_platform_pins import ComposeLoader

REPOSITORY = ROOT.parent
WORKFLOWS = REPOSITORY / ".github/workflows"
IMAGE_DEFAULT = re.compile(r"^\$\{([A-Z_]+_IMAGE):-([\w.-]+):[\w.-]+\}$")


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def matrix_builds():
    """image_name -> SERVICE_ROOT (None for the frontend) from docker-images.yml."""
    builds = {}
    for entry in workflow("docker-images.yml")["jobs"]["build-images"]["strategy"][
        "matrix"
    ]["include"]:
        args = dict(
            line.split("=", 1) for line in entry["build_args"].split("\n") if line
        )
        if entry["file"] == "./dev/docs/Dockerfile":
            builds[entry["image_name"]] = "docs"
        elif entry["context"] == "./frontend":
            builds[entry["image_name"]] = None
        else:
            expected_package = PACKAGE_NAMES.get(
                entry["image_name"], entry["image_name"]
            )
            assert args["SERVICE_NAME"] == expected_package, entry
            builds[entry["image_name"]] = args["SERVICE_ROOT"]
    return builds


def compose_builds(path):
    """image_name -> (SERVICE_ROOT, image variable) for backend Compose builds."""
    document = yaml.load((REPOSITORY / path).read_text(), Loader=ComposeLoader)
    builds = {}
    for service in document["services"].values():
        args = (service.get("build") or {}).get("args") or {}
        if "SERVICE_NAME" in args:
            variable, image = IMAGE_DEFAULT.match(service["image"]).groups()
            assert args["SERVICE_NAME"] == PACKAGE_NAMES.get(image, image), service
            builds[image] = (args["SERVICE_ROOT"], variable)
    return builds


class ServiceRegistryTests(unittest.TestCase):
    def test_release_keys_builds_and_model_services_name_the_same_images(self):
        pin_release = load_script("pin_release")
        images = json.loads(pin_release.RELEASE.read_text())["release"]["images"]
        self.assertEqual(set(BUILDS), pin_release.APPLICATION_IMAGES)
        self.assertEqual(set(MODEL_SERVICES), pin_release.APPLICATION_IMAGES)
        for key, (image_name, _) in BUILDS.items():
            with self.subTest(key=key):
                repository = images[key].split("@", 1)[0].rsplit(":", 1)[0]
                self.assertTrue(repository.endswith("/" + image_name), repository)

    def test_image_workflow_builds_every_release_image_from_its_root(self):
        self.assertEqual(matrix_builds(), dict(BUILDS.values()))

    def test_the_image_workflow_only_publishes_and_every_step_runs(self):
        # Validation builds live in CI's images job, from rehearsal_releases.BUILDS.
        job = workflow("docker-images.yml")["jobs"]["build-images"]
        self.assertNotIn("env", job)
        self.assertEqual([step for step in job["steps"] if "if" in step], [])
        build = next(step for step in job["steps"] if step.get("id") == "build")
        self.assertEqual(build["with"]["push"], "true")
        self.assertNotIn("load", build["with"])

    def test_compose_builds_match_the_image_workflow(self):
        matrix = matrix_builds()
        run_py = (REPOSITORY / "dev/local/run.py").read_text()
        local_images = dict(re.findall(r'\("([A-Z_]+_IMAGE)", "([\w-]+)"\)', run_py))
        for path in ("docker-compose.yml", "dev/local/compose.yml"):
            for image, (root, variable) in compose_builds(path).items():
                with self.subTest(path=path, image=image):
                    self.assertEqual(matrix[image], root)
                    self.assertEqual(
                        f"off-key-{local_images[variable]}", image, variable
                    )

    def test_a_service_image_builds_from_its_own_root_and_the_libraries(self):
        """An image copies backend/libs and its service root, so a service may
        depend on the workspace libraries but not on another service."""
        backend = REPOSITORY / "backend"
        libraries = {
            tomllib.loads(path.read_text())["project"]["name"]
            for path in backend.glob("libs/*/pyproject.toml")
        }
        service_manifests = sorted(
            path
            for path in (backend / "services").rglob("pyproject.toml")
            if ".venv" not in path.parts
        )
        self.assertTrue(service_manifests)
        for path in service_manifests:
            sources = tomllib.loads(path.read_text()).get("tool", {})
            workspace = {
                name
                for name, source in sources.get("uv", {}).get("sources", {}).items()
                if source.get("workspace")
            }
            with self.subTest(service=str(path.parent.relative_to(backend))):
                self.assertLessEqual(workspace, libraries)


if __name__ == "__main__":
    unittest.main()
