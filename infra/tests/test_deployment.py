"""Integration checks for actual Ansible rendering and Docker config parsing."""

import hashlib
import ipaddress
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

import yaml
from support import (
    CLIENTS,
    ROOT,
    TOKEN,
    ansible,
    discovery,
    fixture_release,
    load_script,
    render,
    run,
)

compiler = load_script("compile_stack")
with patch.dict(sys.modules, {"check_application": load_script("check_application")}):
    failed = load_script("failed_tasks")

MOUNTS = {
    "persist_postgres": ("postgres", "/var/lib/postgresql/data"),
}


def read_configuration(directory):
    stack = directory / "stack"
    manifest = json.loads((stack / "validation.json").read_text())
    command = ["docker", "compose", "--env-file", str(stack / ".env")]
    for path in manifest["compose_files"]:
        command += ["-f", path]
    # Shell variables outrank --env-file. Keep local credentials/settings out of
    # the rendered model, which must depend only on the supplied example inputs.
    env = os.environ | {"OFFKEY_REVIEW_SENTINEL": "unexpected-expansion"}
    for line in (stack / ".env").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            env.pop(line.split("=", 1)[0], None)
    config = json.loads(run(*command, "config", "--format", "json", env=env).stdout)
    # Submit the exact resolved JSON model through the same boundary as deployment.
    compatible = json.dumps(compiler.compile_stack(json.loads(json.dumps(config))))
    swarm_config = yaml.safe_load(
        run("docker", "stack", "config", "-c", "-", input=compatible, env=env).stdout
    )
    observation = stack / "observability-model.json"
    if observation.exists():
        run("docker", "stack", "config", "-c", str(observation))
    return {
        "config": config,
        "swarm_config": swarm_config,
        "observability_config": json.loads(
            (stack / "observability-model.json").read_text()
        )
        if (stack / "observability-model.json").exists()
        else None,
        "deployment_secret_material": manifest["deployment_secret_material"],
        "deployment_secret_names": manifest["deployment_secret_names"],
        "routes": yaml.safe_load((stack / "traefik-dynamic.yml").read_text())["http"],
        "landing_html": (stack / "landing.html").read_text()
        if (stack / "landing.html").exists()
        else None,
        "landing_llms": (stack / "landing-llms.txt").read_text()
        if (stack / "landing-llms.txt").exists()
        else None,
        "landing_markdown": (stack / "landing.md").read_text()
        if (stack / "landing.md").exists()
        else None,
        "export": (stack / "broker-route.exports").read_text().strip()
        if (stack / "broker-route.exports").exists()
        else None,
        "persistence_file": (stack / "docker-compose.persistence.yml").exists(),
        "mailpit_files": [
            path.name for path in stack.iterdir() if "mailpit" in path.name
        ],
    }


class DeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="offkey-validation-")
        cls.addClassCleanup(cls.temporary.cleanup)
        directory = Path(cls.temporary.name)
        (directory / "stack").mkdir()
        (directory / "stack/.env.mailpit").write_text("MP_UI_AUTH=legacy-fixture\n")
        all_off = dict.fromkeys(MOUNTS, False)
        # Reuse the destination to exercise removal of stale overlays and keep
        # the export path constant while checking volume identity/rotation.
        cases = [
            ("prod", "prod", {}),
            ("prod-repeat", "prod", {}),
            (
                "prod-token-whitespace",
                "prod",
                {"cloudflare_tunnel_token": " \t" + TOKEN + "\r\n"},
            ),
            (
                "literal-credentials",
                "prod",
                {
                    "postgres_password": "literal-$OFFKEY_REVIEW_SENTINEL-${OFFKEY_REVIEW_SENTINEL}-'\"\\#=\n-trailing\\",
                    "core_database_password": "core-${OFFKEY_REVIEW_SENTINEL}-'\"\\#=\n-tail",
                    "jwt_secret": "synthetic-jwt-$OFFKEY_REVIEW_SENTINEL-'\"\\#=\n-tail",
                    "oauth2_client_secret": "literal-${OFFKEY_REVIEW_SENTINEL}-'\"\\#=\n-tail",
                    "broker_route_login": {
                        "username": "route-${OFFKEY_REVIEW_SENTINEL}",
                        "password": "literal-${OFFKEY_REVIEW_SENTINEL}-'\"\\#=\n-tail",
                    },
                },
            ),
            ("prod-moved", "prod", {"broker_route_nfs_addr": "100.100.10.99"}),
            ("prod-rotated", "prod", {"cloudflare_tunnel_token": TOKEN + "rotated"}),
            (
                "prod-credential-keys",
                "prod",
                {
                    "credential_encryption_key": "a" * 64,
                    "credential_encryption_key_previous": "b" * 64,
                },
            ),
            ("prod-ephemeral", "prod", all_off),
            (
                "prod-ingress-disabled",
                "prod",
                {
                    "broker_route_enabled": False,
                    "system_collection_enabled": False,
                },
            ),
        ]
        cls.results = {}
        for name, environment, overrides in cases:
            result, inputs = render(directory, environment, **overrides)
            if result.returncode:
                raise AssertionError(
                    f"Rendering {name} failed:\n{result.stdout}\n{result.stderr}"
                )
            cls.results[name] = read_configuration(directory) | {
                "inputs": inputs,
                "log": result.stdout,
            }

    def test_credentials_remain_literal_through_compose_and_swarm(self):
        result = self.results["literal-credentials"]
        services, inputs = result["swarm_config"]["services"], result["inputs"]
        self.assertEqual(
            services["postgres"]["environment"]["POSTGRES_PASSWORD"],
            inputs["postgres_password"],
        )
        for service, role in (
            ("core", "aberration_core"),
            ("mqtt-radar", "aberration_radar"),
            ("dojo-worker", "aberration_radar"),
        ):
            environment = services[service]["environment"]
            self.assertEqual(environment["POSTGRES_USER"], role)
            self.assertNotIn(inputs["postgres_password"], environment.values())
        self.assertEqual(
            services["core"]["environment"]["POSTGRES_PASSWORD"],
            inputs["core_database_password"],
        )
        self.assertEqual(
            services["core"]["environment"]["JWT_SECRET"], inputs["jwt_secret"]
        )
        self.assertEqual(
            services["oauth2-proxy"]["environment"]["OAUTH2_PROXY_CLIENT_SECRET"],
            inputs["oauth2_client_secret"],
        )
        self.assertNotIn("TS_AUTHKEY", services["broker-route"]["environment"])
        routes = json.loads(
            result["deployment_secret_material"]["system_broker_routes"]
        )
        self.assertEqual(routes[0]["credential"], inputs["broker_route_login"])

    def test_service_database_logins_are_derived_without_vault_entries(self):
        result = self.results["prod"]
        services, inputs = result["swarm_config"]["services"], result["inputs"]
        passwords = {
            services[service]["environment"]["POSTGRES_PASSWORD"]
            for service in ("postgres", "core", "mqtt-radar")
        }
        self.assertEqual(len(passwords), 3)
        self.assertEqual(
            services["mqtt-radar"]["environment"]["POSTGRES_PASSWORD"],
            services["dojo-worker"]["environment"]["POSTGRES_PASSWORD"],
        )
        self.assertNotIn("core_database_password", inputs)

    def test_route_node_settings_reach_compose_and_swarm(self):
        for name, result in self.results.items():
            if result["inputs"].get("broker_route_enabled") is False:
                # Without a broker route its overlay is left out entirely.
                self.assertNotIn("broker-route", result["config"]["services"])
                self.assertNotIn(
                    "broker-route-state", result["config"].get("volumes", {})
                )
                self.assertNotIn(
                    "system_broker_routes", result["deployment_secret_material"]
                )
                continue
            for model in ("config", "swarm_config"):
                with self.subTest(case=name, model=model):
                    environment = result[model]["services"]["broker-route"][
                        "environment"
                    ]
                    self.assertEqual(
                        environment["TS_EXTRA_ARGS"],
                        result["inputs"]["broker_route_tailscale_extra_args"],
                    )
                    self.assertEqual(
                        environment["TS_HOSTNAME"],
                        result["inputs"]["broker_route_tailscale_hostname"],
                    )

    def test_production_route_identity_changes_only_on_purpose(self):
        # These values decide which node identity production uses and how it
        # joins the source network. A change re-registers or strands the live
        # node, so update the digest only together with a planned migration.
        values = yaml.safe_load(
            (ROOT / "ansible/inventories/prod/group_vars/all/vars.yml").read_text()
        )
        identity = {
            key: values.get(key)
            for key in (
                "broker_route_name",
                "broker_route_host_suffixes",
                "broker_route_hosts",
                "broker_route_require_tls",
                "broker_route_tailscale_extra_args",
                "broker_route_tailscale_hostname",
                "broker_route_state_dir",
                "broker_route_seed_dir",
            )
        }
        self.assertEqual(
            hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
            "357272cb54061246f437fd3ffa11854eb334459b15b62787209400e523aa3a72",
        )

    def test_production_route_covers_the_inventory_hosts_through_the_node(self):
        inventory = yaml.safe_load(
            (ROOT / "ansible/inventories/prod/group_vars/all/vars.yml").read_text()
        )
        result = self.results["prod"]
        routes = json.loads(
            result["deployment_secret_material"]["system_broker_routes"]
        )
        self.assertEqual(
            routes,
            [
                {
                    "name": inventory["broker_route_name"],
                    "hosts": [],
                    "host_suffixes": inventory["broker_route_host_suffixes"],
                    "socks_proxy": {"host": "broker-route", "port": 1055},
                    "require_tls": False,
                    "credential": result["inputs"]["broker_route_login"],
                }
            ],
        )
        # The route secret alone carries hosts and login; core reaches the
        # SOCKS proxy over the network both services share.
        services = result["config"]["services"]
        self.assertTrue(
            set(services["broker-route"]["networks"])
            & set(services["core"]["networks"])
        )

    def test_public_content_drops_credentials_without_changing_auth_routes(self):
        routes = self.results["prod"]["routes"]
        self.assertIn("public-content", routes["routers"]["frontend"]["middlewares"])
        headers = routes["middlewares"]["public-content"]["headers"][
            "customRequestHeaders"
        ]
        self.assertEqual(headers, {"Cookie": "", "Authorization": ""})
        for name in ("api", "oauth2", "traefik-dashboard", "grafana"):
            if name in routes["routers"]:
                self.assertNotIn(
                    "public-content", routes["routers"][name].get("middlewares", [])
                )

    def test_static_sites_are_offloaded_from_production_swarm(self):
        result = self.results["prod"]
        for retired in ("docs", "landing"):
            self.assertNotIn(retired, result["config"]["services"])
            self.assertNotIn(retired, result["routes"]["routers"])
            self.assertNotIn(retired, result["routes"]["services"])
        self.assertNotIn("legacy-app", result["routes"]["routers"])

    def test_every_production_image_is_immutable_and_radar_matches_runtime(self):
        config = self.results["prod"]["config"]
        release = fixture_release()
        for name, service in config["services"].items():
            with self.subTest(service=name):
                self.assertRegex(service["image"], r"@sha256:[0-9a-f]{64}$")
                self.assertIn(service["image"], release["images"].values())
        self.assertEqual(
            config["services"]["core"]["environment"]["TACTIC_RADAR_IMAGE"],
            release["images"]["mqtt_radar"],
        )
        # The pool claims only rows pinned to its own image.
        pool = config["services"]["mqtt-radar"]
        self.assertEqual(pool["image"], release["images"]["mqtt_radar"])
        self.assertEqual(
            pool["environment"]["RADAR_POOL_RUNTIME"], release["images"]["mqtt_radar"]
        )

    def test_credentials_are_scoped_to_the_services_that_need_them(self):
        allowed = {
            "JWT_SECRET": {"core"},
            "POSTGRES_PASSWORD": {
                "postgres",
                "core",
                "mqtt-radar",
                "dojo-worker",
            },
            "EMAIL_PASSWORD": {"core"},
            "OAUTH2_PROXY_CLIENT_SECRET": {"oauth2-proxy"},
            "OAUTH2_PROXY_COOKIE_SECRET": {"oauth2-proxy"},
        }
        for case, result in self.results.items():
            services = result["config"]["services"]
            for key, expected in allowed.items():
                actual = {
                    name
                    for name, service in services.items()
                    if key in service.get("environment", {})
                }
                with self.subTest(case=case, credential=key):
                    self.assertEqual(actual, expected)
            for service in services.values():
                self.assertNotIn("INTERNAL_API_SECRET", service.get("environment", {}))
            self.assertEqual(services["frontend"].get("environment", {}), {})
            # Nothing in the application stack reaches the Docker engine.
            self.assertNotIn("socket-proxy", services)
            self.assertNotIn("docker.sock", json.dumps(services))

    def test_production_uses_resend(self):
        expected = {
            "SMTP_SERVER": "smtp.resend.com",
            "SMTP_PORT": "587",
            "EMAIL_USERNAME": "resend",
            "EMAIL_FROM": "no-reply@aberration.app",
            "MAIL_STARTTLS": "True",
            "MAIL_SSL_TLS": "False",
            "USE_CREDENTIALS": "True",
            "VALIDATE_CERTS": "True",
            "EMAIL_PASSWORD": self.results["prod"]["inputs"]["email_password"],
        }
        settings = self.results["prod"]["config"]["services"]["core"]["environment"]
        for key, value in expected.items():
            self.assertEqual(settings[key], value)

    def test_production_retires_mailpit(self):
        for name, result in self.results.items():
            with self.subTest(case=name):
                config = result["config"]
                routes = result["routes"]
                self.assertNotIn("mailpit", config["services"])
                self.assertNotIn("mailpit", routes["routers"])
                self.assertNotIn("mailpit", routes["services"])
                self.assertEqual(result["mailpit_files"], [])
                self.assertNotIn("mailpit_data", config.get("volumes", {}))
        release = yaml.safe_load(
            (ROOT / "ansible/inventories/prod/group_vars/all/release.yml").read_text()
        )["release"]
        self.assertNotIn("mailpit", release["images"])

    def test_deployment_retires_only_named_production_services_and_can_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            services = root / "services.json"
            retired = {
                "off-key_mailpit",
                "off-key_tailscale-dev-proxy",
                "off-key_api",
                "off-key_tactic",
                "off-key_db-sync",
                "off-key_emqx-main",
                "off-key_mqtt-proxy",
                "off-key_landing",
                "off-key_docs",
            }
            original = [
                "off-key_core",
                "off-key_api",
                "off-key_tactic",
                "off-key_db-sync",
                "off-key_emqx-main",
                "off-key_mqtt-proxy",
                "off-key_landing",
                "off-key_docs",
                "off-key_mailpit",
                "off-key_mailpit-other",
                "off-key_tailscale-dev-proxy",
                "off-key_tailscale-dev-proxy-other",
                "radar-runtime",
            ]
            services.write_text(json.dumps(original))
            docker = root / "docker"
            docker.write_text(
                f"#!{sys.executable}\n"
                "import json, pathlib, sys\n"
                f"state = pathlib.Path({str(services)!r})\n"
                f"retired = {retired!r}\n"
                "args = sys.argv[1:]\n"
                "if args[:2] == ['service', 'ls']:\n"
                "    if 'label=managed_by=tactic' not in args:\n"
                "        print('\\n'.join(json.loads(state.read_text())))\n"
                "elif args[:2] == ['service', 'scale']:\n"
                "    target = args[-1].removesuffix('=0')\n"
                "    assert target in retired, args\n"
                "elif args[:2] == ['service', 'ps']:\n"
                "    assert args[-1] in retired, args\n"
                "elif args[:2] == ['service', 'rm']:\n"
                "    assert args[:2] == ['service', 'rm'] and len(args) == 3, args\n"
                "    assert args[2] in retired, args\n"
                "    current = json.loads(state.read_text())\n"
                "    current.remove(args[2])\n"
                "    state.write_text(json.dumps(current))\n"
                "elif args[:1] == ['ps']:\n"
                "    pass\n"
                "elif args[:2] == ['service', 'inspect']: sys.exit(1)\n"
                "elif args[0] == 'compose':\n"
                "    print(json.dumps({'services': {}}) if args[-2:] == ['--format', 'json'] else 'services: {}')\n"
                "elif args[:2] == ['stack', 'deploy']:\n"
                "    assert '--prune' not in args\n"
                "    assert json.loads(pathlib.Path(args[args.index('-c') + 1]).read_text()) == {'services': {}}\n"
                "else: raise AssertionError(args)\n"
            )
            docker.chmod(0o755)
            inventory = root / "hosts.yml"
            inventory.write_text(
                yaml.safe_dump(
                    {
                        "all": {
                            "children": {
                                "swarm_manager": {
                                    "hosts": {
                                        "localhost": {"ansible_connection": "local"}
                                    }
                                }
                            }
                        }
                    }
                )
            )
            playbook = root / "deploy.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "swarm_manager",
                            "connection": "local",
                            "gather_facts": False,
                            "become": False,
                            "environment": {"PATH": f"{root}:{os.environ['PATH']}"},
                            "vars": {
                                "ansible_python_interpreter": sys.executable,
                                "stack_name": "off-key",
                                "stack_dir": directory,
                                "stack_compose_files": ["fixture.yml"],
                            },
                            "tasks": [
                                {
                                    "include_role": {
                                        "name": "stack_deploy",
                                        "tasks_from": "replaced",
                                    }
                                }
                            ],
                        }
                    ]
                )
            )
            # Retiring twice must be idempotent: the repeat finds nothing to remove.
            for attempt in ("first", "repeat"):
                with self.subTest(attempt=attempt):
                    ansible(
                        "playbook",
                        "-i",
                        str(inventory),
                        str(playbook),
                        "-e",
                        "offkey_env=prod",
                    )
                    expected = [name for name in original if name not in retired]
                    self.assertEqual(json.loads(services.read_text()), expected)

    def test_resend_rejects_placeholder_credentials_and_insecure_transport(self):
        for overrides, expected_error in (
            ({"email_password": ""}, "effective email_password"),
            ({"email_password": "re_xxxxxxxxx"}, "effective email_password"),
            (
                {"email_password": "invalid-secret-must-stay-hidden"},
                "effective email_password",
            ),
            ({"email_username": ""}, "email_username == 'resend'"),
            ({"mail_starttls": "False"}, "mail_starttls | bool"),
            ({"validate_certs": "False"}, "validate_certs | bool"),
            ({"use_credentials": "False"}, "use_credentials | bool"),
        ):
            with (
                self.subTest(overrides=overrides),
                tempfile.TemporaryDirectory() as directory,
            ):
                result, inputs = render(Path(directory), "prod", **overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected_error, result.stdout)
                if inputs["email_password"]:
                    self.assertNotIn(
                        inputs["email_password"], result.stdout + result.stderr
                    )
                self.assertFalse((Path(directory) / "stack").exists())

    def test_operator_sessions_are_short_lived_and_same_site(self):
        environment = self.results["prod"]["config"]["services"]["oauth2-proxy"][
            "environment"
        ]
        self.assertEqual(environment["OAUTH2_PROXY_COOKIE_EXPIRE"], "12h")
        self.assertEqual(environment["OAUTH2_PROXY_COOKIE_REFRESH"], "1h")
        self.assertEqual(environment["OAUTH2_PROXY_COOKIE_SAMESITE"], "lax")

    def test_a_rejected_production_secret_is_named_in_the_public_failure(self):
        # A failed release publishes only its failed task names, so the name must
        # say which vault variable to add or correct; values never leave the run.
        same = "same-" + "s" * 32
        for overrides, variable in (
            ({"radar_checkpoint_secret": "short-secret"}, "radar_checkpoint_secret"),
            ({"forecast_api_token": "short-token"}, "forecast_api_token"),
            (
                # Workers hold this token; it must not be the signing secret.
                {"forecast_api_token": same, "jwt_secret": same},
                "forecast_api_token",
            ),
        ):
            with (
                self.subTest(overrides=overrides),
                tempfile.TemporaryDirectory() as directory,
            ):
                result, _ = render(Path(directory), "prod", **overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((Path(directory) / "stack").exists())
                tasks = failed.failed_tasks(result.stdout.splitlines())
                self.assertEqual(len(tasks), 1)
                self.assertIn(f" {variable}", tasks[0])
                for value in filter(None, overrides.values()):
                    self.assertNotIn(value, result.stdout + result.stderr)

    def test_each_vault_check_names_its_variables(self):
        vault = yaml.safe_load(
            (
                ROOT / "ansible/inventories/prod/group_vars/all/vault.yml.example"
            ).read_text()
        )
        tasks = yaml.safe_load(
            (ROOT / "ansible/roles/stack_prepare/tasks/render.yml").read_text()
        )
        checked = set()
        for task in tasks:
            if "assert" not in task:
                continue
            conditions = " ".join(task["assert"]["that"])
            for variable in vault:
                if re.search(rf"\b{variable}\b", conditions):
                    checked.add(variable)
                    self.assertRegex(task["name"], rf"\b{variable}\b")
        self.assertLessEqual(
            {
                "radar_checkpoint_secret",
            },
            checked,
        )

    def test_nfs_clients_can_mount_the_rendered_export(self):
        for name, result in self.results.items():
            if result["inputs"].get("broker_route_enabled") is False:
                continue
            with self.subTest(case=name):
                volume = result["config"]["volumes"]["broker-route-state"]
                path, *entries = result["export"].split()
                self.assertEqual(volume["driver_opts"]["device"], f":{path}")
                self.assertIn(
                    f"addr={result['inputs']['broker_route_nfs_addr']},",
                    volume["driver_opts"]["o"],
                )
                allowed = []
                for entry in entries:
                    match = re.fullmatch(r"([^()]+)\(([^()]+)\)", entry)
                    self.assertIsNotNone(match, entry)
                    network = ipaddress.ip_network(match[1])
                    self.assertEqual(network.prefixlen, 32)
                    self.assertIn("rw", match[2].split(","))
                    self.assertIn("no_root_squash", match[2].split(","))
                    allowed.append(str(network.network_address))
                self.assertCountEqual(allowed, CLIENTS)

    def test_nfs_volume_is_stable_until_endpoint_changes(self):
        def volume(case):
            return self.results[case]["config"]["volumes"]["broker-route-state"]

        self.assertEqual(volume("prod"), volume("prod-repeat"))
        self.assertIn("changed=0", self.results["prod-repeat"]["log"])
        self.assertNotEqual(volume("prod")["name"], volume("prod-moved")["name"])
        self.assertEqual(
            volume("prod")["driver_opts"]["device"],
            volume("prod-moved")["driver_opts"]["device"],
        )

    def test_persistence_toggles_control_mounts_and_overlay_removal(self):
        expected = {
            "prod": set(MOUNTS),
            "prod-ephemeral": set(),
        }
        for name, enabled in expected.items():
            with self.subTest(case=name):
                result = self.results[name]
                self.assertEqual(result["persistence_file"], bool(enabled))
                for toggle, (service, target) in MOUNTS.items():
                    mounts = result["config"]["services"][service].get("volumes", [])
                    self.assertEqual(
                        any(m["target"] == target for m in mounts), toggle in enabled
                    )

    def test_tunnel_uses_a_versioned_secret_only_in_production(self):
        for name, result in self.results.items():
            with self.subTest(case=name):
                config = result["config"]
                tunnel = config["services"]["cloudflared"]
                secret = tunnel["secrets"][0]
                target = PurePosixPath("/run/secrets") / secret["target"]
                self.assertEqual(str(target), "/run/secrets/cloudflared_tunnel_token")
                token_argument = tunnel["command"].index("--token-file") + 1
                self.assertEqual(tunnel["command"][token_argument], str(target))
                self.assertTrue(config["secrets"][secret["source"]]["external"])
                token = result["inputs"]["cloudflare_tunnel_token"].strip()
                expected_name = (
                    "off-key_cloudflared_tunnel_token_"
                    + hashlib.sha256(token.encode()).hexdigest()[:12]
                )
                self.assertEqual(
                    config["secrets"][secret["source"]]["name"], expected_name
                )
                self.assertEqual(
                    result["deployment_secret_material"]["cloudflared_tunnel_token"],
                    token,
                )
                self.assertNotIn(
                    result["inputs"]["cloudflare_tunnel_token"], json.dumps(config)
                )
        original = self.results["prod"]["config"]["secrets"]
        rotated = self.results["prod-rotated"]["config"]["secrets"]
        self.assertNotEqual(original, rotated)

    def test_deployment_secret_creation_preserves_bytes_and_is_idempotent(self):
        rendered = self.results["prod-token-whitespace"]
        material = rendered["deployment_secret_material"]
        names = rendered["deployment_secret_names"]
        expected = {
            f"off-key_{key}_{hashlib.sha256(value.encode()).hexdigest()[:12]}": value
            for key, value in material.items()
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "secrets.json"
            state.write_text("{}")
            docker = root / "docker"
            docker.write_text(
                f"#!{sys.executable}\n"
                "import json, pathlib, sys\n"
                f"state = pathlib.Path({str(state)!r})\n"
                "args = sys.argv[1:]\n"
                "secrets = json.loads(state.read_text())\n"
                "if args[:2] == ['secret', 'inspect']:\n"
                "    sys.exit(0 if args[2] in secrets else 1)\n"
                "assert args[:2] == ['secret', 'create'] and args[3:] == ['-'], args\n"
                "assert args[2] not in secrets, 'secret was recreated'\n"
                "secrets[args[2]] = sys.stdin.read()\n"
                "state.write_text(json.dumps(secrets))\n"
            )
            docker.chmod(0o755)
            playbook = root / "secrets.yml"
            playbook.write_text(
                """- hosts: localhost
  connection: local
  gather_facts: false
  become: false
  environment:
    PATH: "{{ fixture_path }}"
  tasks:
    - include_role:
        name: stack_prepare
        tasks_from: secrets
"""
            )
            variables = {
                "ansible_python_interpreter": sys.executable,
                "deployment_secret_material": material,
                "deployment_secret_names": names,
                "fixture_path": f"{root}:{os.environ['PATH']}",
            }
            args = (
                "playbook",
                "-i",
                "localhost,",
                str(playbook),
                "-e",
                json.dumps(variables),
            )
            ansible(*args)
            repeated = ansible(*args)
            self.assertIn("changed=0", repeated.stdout)
            self.assertEqual(json.loads(state.read_text()), expected)

    def test_production_secrets_are_scoped_to_the_services_that_need_them(self):
        expected = {
            "cloudflared": {
                "cloudflared_tunnel_token": "/run/secrets/cloudflared_tunnel_token",
            },
            "mqtt-radar": {
                "radar_checkpoint_secret": "RADAR_CHECKPOINT_SECRET",
                "forecast_api_token": "FORECAST_API_TOKEN",
            },
            "dojo-worker": {"forecast_api_token": "FORECAST_API_TOKEN"},
            "forecast": {"forecast_api_token": "FORECAST_API_TOKEN"},
        }
        # Core serves live views, broker checks, direct collection, and RADAR control.
        expected["core"] = {
            "forecast_api_token": "FORECAST_API_TOKEN",
            "system_broker_routes": "SYSTEM_BROKER_ROUTES",
        }
        result = self.results["prod"]
        self.assertEqual(
            set(result["config"]["secrets"]), set(result["deployment_secret_material"])
        )
        for model in ("config", "swarm_config"):
            for service, definition in result[model]["services"].items():
                with self.subTest(model=model, service=service):
                    actual = {
                        secret["source"]: secret["target"]
                        for secret in definition.get("secrets", [])
                    }
                    self.assertEqual(actual, expected.get(service, {}))

    def test_credential_encryption_keys_reach_core_only_as_secrets(self):
        keys = {
            "credential_encryption_key": "CREDENTIAL_ENCRYPTION_KEY",
            "credential_encryption_key_previous": "CREDENTIAL_ENCRYPTION_KEY_PREVIOUS",
        }
        for name in ("prod", "prod-credential-keys"):
            result = self.results[name]
            for model in ("config", "swarm_config"):
                for service, definition in result[model]["services"].items():
                    with self.subTest(case=name, model=model, service=service):
                        self.assertFalse(
                            set(keys.values()) & set(definition.get("environment", {}))
                        )
        self.assertFalse(
            set(keys) & set(self.results["prod"]["deployment_secret_material"])
        )
        result = self.results["prod-credential-keys"]
        for key in keys:
            self.assertEqual(
                result["deployment_secret_material"][key], result["inputs"][key]
            )
        for model in ("config", "swarm_config"):
            for service, definition in result[model]["services"].items():
                with self.subTest(model=model, service=service):
                    mounted = {
                        secret["source"]: secret["target"]
                        for secret in definition.get("secrets", [])
                        if secret["source"] in keys
                    }
                    self.assertEqual(mounted, keys if service == "core" else {})

    def test_forecast_service_is_internal_pinned_and_reached_with_a_secret_token(
        self,
    ):
        result = self.results["prod"]
        for model in ("config", "swarm_config"):
            services = result[model]["services"]
            forecast = services["forecast"]
            with self.subTest(model=model):
                # Workers reach it on the app network; nothing publishes it.
                self.assertEqual(set(forecast["networks"]), {"app-network"})
                self.assertNotIn("ports", forecast)
                self.assertNotIn("forecast", json.dumps(result["routes"]))
                # Downloaded weights outlive the task.
                self.assertEqual(
                    [
                        (mount["type"], mount["source"], mount["target"])
                        for mount in forecast["volumes"]
                    ],
                    [("volume", "forecast_models", "/models")],
                )
                environment = forecast["environment"]
                self.assertEqual(environment["FORECAST_CACHE_DIR"], "/models")
                # Every checkpoint the composer offers, each at one Hub commit.
                pins = dict(
                    item.split("@")
                    for item in environment["FORECAST_TIMESTRAL_MODELS"].split(",")
                )
                self.assertEqual(
                    set(pins),
                    {
                        f"mistralai/Timestral-{size}"
                        for size in ("5M", "28M", "123M", "209M")
                    },
                )
                for pin in pins.values():
                    self.assertRegex(pin, r"^[0-9a-f]{40}$")
                self.assertEqual(len(set(pins.values())), len(pins))
                limits = forecast["deploy"]["resources"]["limits"]
                self.assertEqual(int(limits["memory"]), 4 * 2**30)
                self.assertEqual(float(limits["cpus"]), 2.0)
                self.assertEqual(forecast["deploy"]["replicas"], 1)
                self.assertIn("/health/live", " ".join(forecast["healthcheck"]["test"]))
                # Core hands the address to RADAR workers and preflight jobs.
                self.assertEqual(
                    services["core"]["environment"]["TACTIC_FORECAST_API_URL"],
                    "http://forecast:8020",
                )
                self.assertEqual(
                    services["dojo-worker"]["environment"]["FORECAST_API_URL"],
                    "http://forecast:8020",
                )
                # The token is only ever a mounted secret.
                for name, service in services.items():
                    self.assertNotIn(
                        "FORECAST_API_TOKEN", service.get("environment", {}), name
                    )
        # Without a vault entry the token is derived from the signing secret,
        # one way, so a release needs no new secret.
        signing = result["config"]["services"]["core"]["environment"]["JWT_SECRET"]
        token = result["deployment_secret_material"]["forecast_api_token"]
        self.assertEqual(
            token,
            hashlib.sha256(f"{signing}:forecast-api-token".encode()).hexdigest(),
        )
        self.assertNotIn(token, json.dumps(result["config"]))
        with tempfile.TemporaryDirectory() as directory:
            own = "forecast-" + "f" * 40
            rendered, _ = render(Path(directory), "prod", forecast_api_token=own)
            self.assertEqual(rendered.returncode, 0, rendered.stdout)
            manifest = json.loads(
                (Path(directory) / "stack/validation.json").read_text()
            )
            self.assertEqual(
                manifest["deployment_secret_material"]["forecast_api_token"], own
            )

    def test_public_site_and_dashboard_are_separate(self):
        result = self.results["prod"]
        config = result["config"]
        routes = result["routes"]
        routers = routes["routers"]
        dashboard = "https://dashboard.aberration.app"
        self.assertEqual(
            routers["frontend"]["rule"], "Host(`dashboard.aberration.app`)"
        )
        self.assertEqual(
            routers["api"]["rule"],
            "Host(`dashboard.aberration.app`) && PathPrefix(`/api`)",
        )
        # Traefik uses rule length when priority is omitted.
        self.assertGreater(
            routers["api"].get("priority", len(routers["api"]["rule"])),
            routers["frontend"].get("priority", len(routers["frontend"]["rule"])),
        )
        api_env = config["services"]["core"]["environment"]
        self.assertEqual(api_env["FRONTEND_BASE_URL"], dashboard)
        self.assertEqual(json.loads(api_env["CORS_ALLOWED_ORIGINS"]), [dashboard])
        self.assertEqual(api_env["DEMO_MODE"], "false")

        with tempfile.TemporaryDirectory() as directory:
            import importlib.util

            spec = importlib.util.spec_from_file_location(
                "landing_build", ROOT.parent / "sites/landing/build.py"
            )
            builder = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(builder)
            built = builder.build_landing(Path(directory) / "landing")
            landing_html = (built / "index.html").read_text()
            self.assertIn(f'href="{dashboard}/"', landing_html)
            self.assertNotIn("{{", landing_html)
            self.assertEqual(
                re.findall(r'<link rel="(?:apple-touch-)?icon"[^>]*>', landing_html),
                [
                    '<link rel="icon" href="/favicon.ico" sizes="32x32">',
                    '<link rel="icon" type="image/svg+xml" href="/favicon.svg">',
                    '<link rel="apple-touch-icon" href="/apple-touch-icon.png">',
                ],
            )
            for icon in ("favicon.svg", "favicon.ico", "apple-touch-icon.png"):
                self.assertEqual(
                    (built / icon).read_bytes(),
                    (ROOT.parent / "assets/brand" / icon).read_bytes(),
                )
            self.assertIn(
                "<title>Aberration – Agentic Monitoring</title>", landing_html
            )
            self.assertIn(
                'href="https://demo.aberration.app/sources">Demo ',
                landing_html,
            )
            assets = json.loads(
                (ROOT.parent / "sites/landing/landing-assets.json").read_text()
            )
            for asset in assets:
                with self.subTest(image=asset["file"]):
                    data = (built / "assets" / asset["file"]).read_bytes()
                    self.assertEqual(hashlib.sha256(data).hexdigest(), asset["sha256"])
            shown = re.findall(r'<img\b[^>]*src="/assets/([^"]+)"', landing_html)
            self.assertTrue(shown)
            self.assertLessEqual(set(shown), {asset["file"] for asset in assets})
            self.assertNotIn("hero-pipes-v1.webp", shown)
            headers = (built / "_headers").read_text()
            self.assertIn("default-src 'none'", headers)
            self.assertIn("img-src 'self' data:", headers)
            self.assertIn("Vary: Accept", headers)
            function = (built / "functions/index.js").read_text()
            self.assertIn("text\\/markdown", function)

    def test_grafana_sits_behind_the_admin_gate_on_its_own_network(self):
        result = self.results["prod"]
        config, routes = result["config"], result["routes"]
        router = routes["routers"]["grafana"]
        self.assertEqual(router["rule"], "Host(`grafana.aberration.app`)")
        self.assertEqual(router["middlewares"], ["oauth-errors", "oauth-auth"])
        self.assertEqual(
            routes["services"]["grafana"]["loadBalancer"]["servers"],
            [{"url": "http://off-key_grafana:3000"}],
        )
        # Grafana trusts the user header only oauth-auth sets for Traefik.
        self.assertIn(
            "X-Auth-Request-User",
            routes["middlewares"]["oauth-auth"]["forwardAuth"]["authResponseHeaders"],
        )
        services = result["observability_config"]["services"]
        for name in ("alloy", "loki", "grafana"):
            self.assertEqual(set(services[name]["networks"]), {"observability-network"})
        self.assertIn(
            "observability-network", config["services"]["traefik"]["networks"]
        )
        self.assertTrue(config["networks"]["observability-network"]["internal"])
        for public in ("cloudflared", "frontend", "oauth2-proxy"):
            self.assertNotIn(
                "observability-network", config["services"][public]["networks"]
            )

        grafana = services["grafana"]["environment"]
        self.assertEqual(grafana["GF_AUTH_PROXY_ENABLED"], "true")
        self.assertEqual(grafana["GF_AUTH_PROXY_HEADER_NAME"], "X-Auth-Request-User")
        for disabled in (
            "GF_AUTH_BASIC_ENABLED",
            "GF_AUTH_ANONYMOUS_ENABLED",
            "GF_USERS_ALLOW_SIGN_UP",
        ):
            self.assertEqual(grafana[disabled], "false")
        self.assertEqual(grafana["GF_AUTH_DISABLE_LOGIN_FORM"], "true")
        self.assertEqual(
            grafana["GF_SERVER_ROOT_URL"], "https://grafana.aberration.app/"
        )
        self.assertFalse(services["grafana"].get("secrets"))

        alloy = services["alloy"]
        self.assertEqual(alloy["deploy"]["mode"], "global")
        socket = next(
            volume
            for volume in services["alloy-docker"]["volumes"]
            if volume.get("target") == "/var/run/docker.sock"
        )
        self.assertTrue(socket["read_only"])
        self.assertFalse(alloy.get("ports"))
        for name in ("loki", "grafana"):
            self.assertNotIn(
                "/var/run/docker.sock",
                [volume.get("target") for volume in services[name].get("volumes", [])],
            )
            self.assertEqual(
                services[name]["deploy"]["placement"]["constraints"],
                ["node.role == worker", "node.hostname == DDSS-2"],
            )
        # Content-addressed config names rotate together with any edit.
        for item in services["grafana"]["configs"] + services["alloy"]["configs"]:
            self.assertRegex(
                result["observability_config"]["configs"][item["source"]]["name"],
                rf"^{item['source']}_[0-9a-f]{{12}}$",
            )

    def test_landing_page_publishes_llms_txt_and_markdown(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "landing_build", ROOT.parent / "sites/landing/build.py"
        )
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        with tempfile.TemporaryDirectory() as directory:
            built = builder.build_landing(Path(directory) / "landing")
            llms = (built / "llms.txt").read_text()
            markdown = (built / "index.md").read_text()
            html = (built / "index.html").read_text()
        # llmstxt.org: an H1 name, then a blockquote summary.
        self.assertTrue(llms.startswith("# Aberration\n\n> "))
        for text in (llms, markdown):
            self.assertNotIn("{{", text)
            self.assertIn("https://dashboard.aberration.app/api/openapi.json", text)
            self.assertIn("[Public demo](https://demo.aberration.app/sources)", text)
        self.assertIn("(https://aberration.app/index.md)", llms)
        self.assertIn(
            "https://docs.aberration.app/llms.txt",
            llms,
        )
        self.assertIn('href="/llms.txt"', html)
        self.assertIn('type="text/markdown" href="/index.md"', html)

    def test_old_account_links_redirect_to_the_dashboard(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "landing_build", ROOT.parent / "sites/landing/build.py"
        )
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        with tempfile.TemporaryDirectory() as directory:
            built = builder.build_landing(Path(directory) / "landing")
            redirects = (built / "_redirects").read_text()
        for prefix in (
            "login",
            "verify",
            "reset-password",
            "details",
            "monitoring",
            "anomalies",
        ):
            self.assertIn(
                f"/{prefix} https://dashboard.aberration.app/{prefix} 301", redirects
            )
            self.assertIn(
                f"/{prefix}/* https://dashboard.aberration.app/{prefix}/:splat 301",
                redirects,
            )

    def test_production_collection_and_radar_use_targeted_secrets(self):
        config = self.results["prod"]["config"]
        self.assertNotIn("emqx-main", config["services"])
        self.assertNotIn("mqtt-proxy", config["services"])
        self.assertNotIn("api", config["services"])
        self.assertNotIn("tactic", config["services"])
        self.assertNotIn("db-sync", config["services"])
        radar = config["services"]["mqtt-radar"]
        core = config["services"]["core"]
        # Monitors read the stored log; the pool holds no broker login.
        self.assertFalse(
            {key for key in radar["environment"] if key.startswith("RADAR_MQTT")}
        )
        self.assertEqual(
            radar["command"], ["/app/bin/python", "-m", "off_key_radar.pool"]
        )
        self.assertEqual(
            {secret["target"] for secret in radar["secrets"]},
            {"RADAR_CHECKPOINT_SECRET", "FORECAST_API_TOKEN"},
        )
        self.assertIn("app-network", core["networks"])
        self.assertEqual(core["environment"]["SYSTEM_LIVE_ENABLED"], "true")
        self.assertEqual(core["environment"]["SYSTEM_COLLECTION_ENABLED"], "true")
        # Only core shares the unauthenticated SOCKS proxy's network.
        self.assertEqual(
            set(config["services"]["broker-route"]["networks"]),
            {"broker-route-network"},
        )
        self.assertEqual(
            {
                name
                for name, service in config["services"].items()
                if "broker-route-network" in service.get("networks", {})
            },
            {"broker-route", "core"},
        )
        self.assertNotIn("cap_add", config["services"]["broker-route"])
        self.assertEqual(
            config["services"]["broker-route"]["image"],
            yaml.safe_load(
                (
                    ROOT / "ansible/inventories/prod/group_vars/all/release.yml"
                ).read_text()
            )["release"]["images"]["tailscale"],
        )
        rendered = json.dumps(config)
        for value in self.results["prod"]["inputs"]["broker_route_login"].values():
            self.assertNotIn(value, rendered)

    def test_collection_controller_is_provisioned_in_every_environment(self):
        for environment in ("prod",):
            with self.subTest(environment=environment):
                config = self.results[environment]["config"]
                services = config["services"]
                controller = services["core"]
                self.assertEqual(
                    controller["environment"]["SYSTEM_COLLECTION_ENABLED"],
                    "true",
                )
                self.assertEqual(
                    {secret["target"] for secret in controller["secrets"]},
                    {
                        # For the composer's list of forecast models.
                        "FORECAST_API_TOKEN",
                        "SYSTEM_BROKER_ROUTES",
                    },
                )
                rendered = json.dumps(config)
                for value in self.results[environment]["inputs"][
                    "broker_route_login"
                ].values():
                    self.assertNotIn(value, rendered)

    def test_service_environment_is_read(self):
        """Every key a first-party service receives is read by code it runs."""
        backend = ROOT.parent / "backend"
        sources = {
            # Core composes the gateway, domain, runtime CLI, and deploy probe.
            "core": [
                backend / "services/core/src",
                backend / "libs/gateway/src",
                backend / "libs/domain/src",
                ROOT / "scripts/check_application.py",
            ],
            "dojo-worker": [backend / "services/radar/src"],
            "forecast": [backend / "services/forecast/service/src"],
        }
        shared = [backend / "libs/core/src"]

        def text(paths):
            files = (
                [path] if path.is_file() else sorted(path.rglob("*")) for path in paths
            )
            return "\n".join(
                file.read_text()
                for group in files
                for file in group
                if file.suffix in {".py", ".yaml", ".yml"}
            )

        services = self.results["prod"]["config"]["services"]
        for service, paths in sources.items():
            code = text(paths + shared)
            for key in services[service]["environment"]:
                with self.subTest(service=service, key=key):
                    self.assertRegex(code, rf"\b{re.escape(key)}\b")

    def test_traefik_reaches_production_by_stack_qualified_names(self):
        result = self.results["prod"]
        urls = {
            name: service["loadBalancer"]["servers"][0]["url"]
            for name, service in result["routes"]["services"].items()
        }
        for url in urls.values():
            self.assertTrue(url.startswith("http://off-key_"), url)

    def test_readiness_receives_the_collection_switch(self):
        for name in ("prod", "prod-ingress-disabled"):
            services = self.results[name]["swarm_config"]["services"]
            expected = "false" if name == "prod-ingress-disabled" else "true"
            self.assertEqual(
                services["core"]["environment"]["SYSTEM_COLLECTION_ENABLED"],
                expected,
            )

    def test_core_cannot_open_more_than_twelve_database_connections(self):
        core = self.results["prod"]["swarm_config"]["services"]["core"]
        self.assertEqual(core["environment"]["POSTGRES_ASYNC_POOL_SIZE"], "12")
        self.assertEqual(core["environment"]["POSTGRES_ASYNC_MAX_OVERFLOW"], "0")
        self.assertEqual(
            core["environment"]["POSTGRES_ASYNC_POOL_TIMEOUT_SECONDS"], "5"
        )

    def test_invalid_nfs_addresses_fail_before_rendering(self):
        for addresses in ([], ["100.100.10.999"], ["100.100.10.2\n100.100.10.3"]):
            with (
                self.subTest(addresses=addresses),
                tempfile.TemporaryDirectory() as directory,
            ):
                result, _ = render(
                    Path(directory),
                    "prod",
                    broker_route_nfs_backend_ips=discovery(addresses),
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(
                    (Path(directory) / "stack/broker-route.exports").exists()
                )
                self.assertIn("NFS", result.stdout)
