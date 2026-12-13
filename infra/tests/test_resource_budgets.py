"""Guard Swarm memory budgets, demo sizing, and the 4-container Compose appliance."""

import json
import tempfile
import unittest
from pathlib import Path

import yaml
from support import ROOT, render, run

REPOSITORY = ROOT.parent
STACK_DIR = ROOT / "stack"

SWARM_COMPOSE_FILES = (
    "docker-compose.swarm.yml",
    "docker-compose.traefik.yml",
    "docker-compose.oauth2.yml",
    "docker-compose.cloudflared.yml.j2",
    "docker-compose.broker-route.yml",
    "docker-compose.demo.yml.j2",
    "docker-compose.observability.yml",
)

GIB = 1024**3


def _service_memory_bytes(service: dict, bucket: str) -> int:
    resources = service.get("deploy", {}).get("resources", {})
    raw = resources.get(bucket, {}).get("memory")
    if raw is None:
        return 0
    return int(raw)


def _service_replicas(service: dict) -> int:
    replicas = service.get("deploy", {}).get("replicas")
    return int(replicas) if replicas is not None else 1


class ResourceBudgetTests(unittest.TestCase):
    def test_every_swarm_service_defines_a_memory_limit(self):
        checked = 0
        for filename in SWARM_COMPOSE_FILES:
            document = yaml.safe_load((STACK_DIR / filename).read_text())
            for name, definition in (document.get("services") or {}).items():
                # Skip pure overlay fragments (e.g. core network/secret attachments)
                # that inherit their resource block from the base compose file.
                if not definition or "image" not in definition:
                    continue
                checked += 1
                with self.subTest(file=filename, service=name):
                    limit = (
                        definition.get("deploy", {})
                        .get("resources", {})
                        .get("limits", {})
                        .get("memory")
                    )
                    self.assertTrue(
                        limit,
                        f"{filename}:{name} must define deploy.resources.limits.memory",
                    )
        self.assertGreaterEqual(checked, 15)

    def test_appliance_compose_ships_four_budgeted_services_plus_opt_in_forecast(self):
        base = [
            "docker",
            "compose",
            "--env-file",
            str(REPOSITORY / ".env.appliance.example"),
            "-f",
            str(REPOSITORY / "compose.appliance.yml"),
        ]
        default_model = json.loads(run(*base, "config", "--format", "json").stdout)
        default_services = default_model["services"]
        self.assertEqual(
            set(default_services),
            {"timescaledb", "core", "radar", "frontend"},
        )
        for name, service in default_services.items():
            with self.subTest(service=name):
                self.assertGreater(_service_memory_bytes(service, "limits"), 0)
                self.assertGreater(_service_memory_bytes(service, "reservations"), 0)

        self.assertEqual(
            default_services["radar"]["environment"]["RADAR_POOL_DOJO_WORKERS"],
            "1",
        )
        # An upgrade changes the images' version, never the name that monitor
        # workloads are pinned to, or no pool would claim them again.
        runtime = default_services["radar"]["environment"]["RADAR_POOL_RUNTIME"]
        self.assertEqual(
            default_services["core"]["environment"]["TACTIC_RADAR_IMAGE"], runtime
        )
        self.assertNotIn(":", runtime)
        for name in ("core", "radar", "frontend"):
            with self.subTest(versioned=name):
                self.assertTrue(default_services[name]["image"].endswith(":0.1.0"))
        self.assertRegex(
            default_services["timescaledb"]["image"], r"@sha256:[0-9a-f]{64}$"
        )

        forecast_model = json.loads(
            run(*base, "--profile", "forecast", "config", "--format", "json").stdout
        )
        forecast_services = forecast_model["services"]
        self.assertEqual(
            set(forecast_services),
            {"timescaledb", "core", "radar", "frontend", "forecast"},
        )
        self.assertGreater(
            _service_memory_bytes(forecast_services["forecast"], "limits"), 0
        )

    def test_demo_inventory_fits_single_node_memory_budget(self):
        demo = yaml.safe_load(
            (ROOT / "ansible/inventories/demo/group_vars/all/vars.yml").read_text()
        )
        demo.pop("stack_dir")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            result, _ = render(
                directory,
                "demo",
                **demo,
                demo_viewer_password="viewer-" + "v" * 40,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            stack = directory / "stack"
            selected = json.loads((stack / "validation.json").read_text())
            args = [
                "docker",
                "compose",
                "--project-name",
                "off-key-demo",
                "--env-file",
                str(stack / ".env"),
            ]
            for file in selected["compose_files"]:
                args.extend(["-f", file])
            model = json.loads(run(*args, "config", "--format", "json").stdout)

        services = model["services"]
        self.assertEqual(_service_replicas(services["mqtt-radar"]), 1)
        self.assertEqual(_service_replicas(services["dojo-worker"]), 1)

        total_limits = 0
        total_reservations = 0
        for name, service in services.items():
            limit = _service_memory_bytes(service, "limits")
            reservation = _service_memory_bytes(service, "reservations")
            replicas = _service_replicas(service)
            with self.subTest(service=name):
                self.assertGreater(
                    limit, 0, f"demo service {name} missing memory limit"
                )
            total_limits += limit * replicas
            total_reservations += reservation * replicas

        self.assertLessEqual(
            total_limits,
            8 * GIB,
            f"demo total memory limits ({total_limits / GIB:.2f} GiB) exceed 8 GiB",
        )
        self.assertLessEqual(
            total_reservations,
            2 * GIB,
            f"demo total memory reservations ({total_reservations / GIB:.2f} GiB) exceed 2 GiB",
        )


if __name__ == "__main__":
    unittest.main()
