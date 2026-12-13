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

MIB = 1024**2
GIB = 1024**3
MIN_RADAR_SUPERVISOR_HEADROOM_BYTES = 512 * MIB


def _parse_memory_bytes(raw: str | int) -> int:
    if isinstance(raw, int):
        return raw
    text = str(raw).strip().lower()
    for suffix, scale in (("g", GIB), ("m", MIB), ("k", 1024)):
        if text.endswith(suffix):
            return int(float(text[:-1]) * scale)
    return int(text)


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
    def _assert_radar_pool_headroom(
        self,
        *,
        label: str,
        container_limit_bytes: int,
        monitor_capacity: int,
        preflight_capacity: int,
        child_limit_bytes: int,
        dojo_workers: int = 0,
        dojo_limit_bytes: int = 0,
    ) -> None:
        self.assertGreaterEqual(
            preflight_capacity,
            1,
            f"{label}: RADAR pool must reserve at least 1 preflight slot",
        )
        allocated = (
            monitor_capacity * child_limit_bytes + dojo_workers * dojo_limit_bytes
        )
        headroom = container_limit_bytes - allocated
        self.assertGreaterEqual(
            headroom,
            MIN_RADAR_SUPERVISOR_HEADROOM_BYTES,
            f"{label}: RADAR container limit ({container_limit_bytes // MIB} MiB) "
            f"leaves only {headroom // MIB} MiB headroom after "
            f"{monitor_capacity}x{child_limit_bytes // MIB} MiB monitors and "
            f"{dojo_workers}x{dojo_limit_bytes // MIB} MiB dojo workers",
        )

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

    def test_appliance_compose_ships_budgeted_services_and_backup_plus_opt_in_forecast(
        self,
    ):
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
            {"timescaledb", "database-roles", "backup", "core", "radar", "frontend"},
        )
        self.assertEqual(default_services["database-roles"]["restart"], "no")
        for name, service in default_services.items():
            with self.subTest(service=name):
                self.assertGreater(_service_memory_bytes(service, "limits"), 0)
                self.assertGreater(_service_memory_bytes(service, "reservations"), 0)

        radar_env = default_services["radar"]["environment"]
        core_env = default_services["core"]["environment"]
        self.assertEqual(radar_env["RADAR_POOL_DOJO_WORKERS"], "1")
        self._assert_radar_pool_headroom(
            label="appliance",
            container_limit_bytes=_service_memory_bytes(
                default_services["radar"], "limits"
            ),
            monitor_capacity=int(radar_env["RADAR_POOL_CAPACITY"]),
            preflight_capacity=int(radar_env["RADAR_POOL_PREFLIGHT_CAPACITY"]),
            child_limit_bytes=_parse_memory_bytes(core_env["TACTIC_POOL_MEMORY_LIMIT"]),
            dojo_workers=int(radar_env["RADAR_POOL_DOJO_WORKERS"]),
            dojo_limit_bytes=int(radar_env["DOJO_MEMORY_LIMIT_MB"]) * MIB,
        )
        # An upgrade changes the images' version, never the name that monitor
        # workloads are pinned to, or no pool would claim them again.
        runtime = default_services["radar"]["environment"]["RADAR_POOL_RUNTIME"]
        self.assertEqual(
            default_services["core"]["environment"]["TACTIC_RADAR_IMAGE"], runtime
        )
        self.assertNotIn(":", runtime)
        for name in ("database-roles", "core", "radar", "frontend"):
            with self.subTest(versioned=name):
                self.assertTrue(default_services[name]["image"].endswith(":1.0.0"))
        for name in ("timescaledb", "backup"):
            with self.subTest(pinned_db=name):
                self.assertRegex(
                    default_services[name]["image"], r"@sha256:[0-9a-f]{64}$"
                )

        forecast_model = json.loads(
            run(*base, "--profile", "forecast", "config", "--format", "json").stdout
        )
        forecast_services = forecast_model["services"]
        self.assertEqual(
            set(forecast_services),
            {
                "timescaledb",
                "database-roles",
                "backup",
                "core",
                "radar",
                "frontend",
                "forecast",
            },
        )
        self.assertGreater(
            _service_memory_bytes(forecast_services["forecast"], "limits"), 0
        )

    def test_prod_inventory_radar_pool_leaves_supervisor_headroom(self):
        prod = yaml.safe_load(
            (ROOT / "ansible/inventories/prod/group_vars/all/vars.yml").read_text()
        )
        self._assert_radar_pool_headroom(
            label="prod",
            container_limit_bytes=_parse_memory_bytes(prod["radar_pool_memory_limit"]),
            monitor_capacity=int(prod["radar_pool_capacity"]),
            preflight_capacity=int(prod["radar_pool_preflight_capacity"]),
            child_limit_bytes=_parse_memory_bytes(prod["tactic_pool_memory_limit"]),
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
        radar_env = services["mqtt-radar"]["environment"]
        core_env = services["core"]["environment"]
        self._assert_radar_pool_headroom(
            label="demo",
            container_limit_bytes=_service_memory_bytes(
                services["mqtt-radar"], "limits"
            ),
            monitor_capacity=int(radar_env["RADAR_POOL_CAPACITY"]),
            preflight_capacity=int(radar_env["RADAR_POOL_PREFLIGHT_CAPACITY"]),
            child_limit_bytes=_parse_memory_bytes(core_env["TACTIC_POOL_MEMORY_LIMIT"]),
        )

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
