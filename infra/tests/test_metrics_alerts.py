"""Prometheus, its alert rules and Alertmanager, as the observability role renders them."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import yaml
from support import ROOT, render, run

STACK = ROOT / "stack"
IMAGES = json.loads(
    (ROOT / "ansible/inventories/prod/group_vars/all/release.yml").read_text()
)["release"]["images"]


def scrape_names():
    config = yaml.safe_load((STACK / "prometheus.yml").read_text())
    return {
        name
        for job in config["scrape_configs"]
        for discovery in job.get("dns_sd_configs", [])
        for name in discovery["names"]
    }


def tool(image, entrypoint, *args, mounts=()):
    """Run a checker from a pinned image, offline."""
    volumes = []
    for source, target in mounts:
        volumes += ["-v", f"{source}:{target}:ro"]
    return run(
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--entrypoint",
        entrypoint,
        *volumes,
        image,
        *args,
        timeout=600,
    )


class RenderedMetricsTests(unittest.TestCase):
    """One production render, checked from every side; rendering takes long."""

    def test_the_rendered_stack_scrapes_alerts_and_mails_operators(self):
        with tempfile.TemporaryDirectory(prefix="offkey-metrics-") as temporary:
            directory = Path(temporary)
            result, self.inputs = render(
                directory,
                "prod",
                operator_alert_recipients=["ops@example.com", "oncall@example.com"],
            )
            if result.returncode:
                raise AssertionError(f"Rendering failed:\n{result.stdout}")
            self.stack = directory / "stack"
            self.model = json.loads(
                (self.stack / "observability-model.json").read_text()
            )
            self.services = self.model["services"]
            for check in (
                self.check_prometheus_reaches_the_application_only_to_scrape,
                self.check_core_and_the_pool_serve_metrics_on_the_scraped_port,
                self.check_alertmanager_mails_operators_without_its_password,
                self.check_amtool_accepts_the_rendered_alertmanager_config,
                self.check_node_exporters_read_the_host_without_writing_it,
                self.check_every_new_service_has_a_bounded_budget_and_pinned_image,
            ):
                with self.subTest(check.__name__):
                    check()

    def check_prometheus_reaches_the_application_only_to_scrape(self):
        prometheus = self.services["prometheus"]
        self.assertEqual(
            set(prometheus["networks"]), {"observability-network", "app-network"}
        )
        self.assertFalse(prometheus.get("ports"))
        self.assertFalse(prometheus.get("secrets"))
        self.assertEqual(
            prometheus["deploy"]["placement"]["constraints"],
            ["node.role == worker", "node.hostname == DDSS-2"],
        )
        application = yaml.safe_load((STACK / "docker-compose.swarm.yml").read_text())[
            "services"
        ]
        observability = set(self.services)
        for name in scrape_names():
            service = name.removeprefix("tasks.")
            self.assertIn(service, set(application) | observability, name)

    def check_core_and_the_pool_serve_metrics_on_the_scraped_port(self):
        environment = yaml.safe_load(
            (self.stack / "docker-compose.environment.yml").read_text()
        )["services"]
        config = yaml.safe_load((STACK / "prometheus.yml").read_text())
        aberration = next(
            job for job in config["scrape_configs"] if job["job_name"] == "aberration"
        )
        port = aberration["dns_sd_configs"][0]["port"]
        for service in ("core", "mqtt-radar"):
            self.assertEqual(
                environment[service]["environment"]["METRICS_PORT"], str(port)
            )
        self.assertNotIn("METRICS_PORT", environment["dojo-worker"]["environment"])

    def check_alertmanager_mails_operators_without_its_password(self):
        rendered = (self.stack / "alertmanager.yml").read_text()
        password = self.inputs["email_password"]
        self.assertNotIn(password, rendered)
        self.assertEqual(
            (self.stack / "alertmanager-smtp-password").read_text(), password
        )
        config = yaml.safe_load(rendered)
        self.assertEqual(
            config["global"]["smtp_auth_password_file"], "/run/secrets/smtp_password"
        )
        self.assertEqual(config["global"]["smtp_smarthost"], "smtp.resend.com:587")
        self.assertTrue(config["global"]["smtp_require_tls"])
        receivers = config["receivers"][0]["email_configs"]
        self.assertEqual(
            [item["to"] for item in receivers],
            ["ops@example.com", "oncall@example.com"],
        )
        self.assertIn("{{ .CommonAnnotations.summary }}", rendered)
        alertmanager = self.services["alertmanager"]
        self.assertEqual(
            set(alertmanager["networks"]), {"observability-network", "alert-egress"}
        )
        self.assertFalse(self.model["networks"]["alert-egress"].get("internal"))
        self.assertTrue(self.model["networks"]["observability-network"]["internal"])
        self.assertEqual(
            [item["target"] for item in alertmanager["secrets"]], ["smtp_password"]
        )
        # A changed password is a new secret: Swarm secrets are immutable.
        self.assertRegex(
            self.model["secrets"]["alertmanager_smtp_password"]["name"],
            r"^alertmanager_smtp_password_[0-9a-f]{12}$",
        )

    def check_amtool_accepts_the_rendered_alertmanager_config(self):
        tool(
            IMAGES["alertmanager"],
            "amtool",
            "check-config",
            "/config/alertmanager.yml",
            mounts=[(str(self.stack / "alertmanager.yml"), "/config/alertmanager.yml")],
        )

    def check_node_exporters_read_the_host_without_writing_it(self):
        exporter = self.services["node-exporter"]
        self.assertEqual(exporter["deploy"]["mode"], "global")
        self.assertTrue(exporter["read_only"])
        self.assertEqual(exporter["user"], "65534:65534")
        for volume in exporter["volumes"]:
            self.assertTrue(volume["read_only"], volume)
        self.assertEqual(
            {volume["source"] for volume in exporter["volumes"]},
            {"/", "/var/lib/offkey-node-metrics"},
        )

    def check_every_new_service_has_a_bounded_budget_and_pinned_image(self):
        for name, key in (
            ("prometheus", "prometheus"),
            ("alertmanager", "alertmanager"),
            ("node-exporter", "node_exporter"),
        ):
            service = self.services[name]
            self.assertEqual(service["image"], IMAGES[key])
            for kind in ("limits", "reservations"):
                budget = service["deploy"]["resources"][kind]
                self.assertTrue(budget["memory"] and float(budget["cpus"]) > 0)


class AlertRuleTests(unittest.TestCase):
    """promtool and amtool from the pinned images check what CI deploys."""

    def test_rules_pass_their_unit_tests_and_the_config_loads_them(self):
        stack = str(STACK)
        tool(
            IMAGES["prometheus"],
            "promtool",
            "test",
            "rules",
            "/rules/prometheus-alerts.test.yml",
            mounts=[(stack, "/rules")],
        )
        tool(
            IMAGES["prometheus"],
            "promtool",
            "check",
            "config",
            "--syntax-only",
            "/etc/prometheus/prometheus.yml",
            mounts=[
                (f"{stack}/prometheus.yml", "/etc/prometheus/prometheus.yml"),
                (f"{stack}/prometheus-alerts.yml", "/etc/prometheus/alerts.yml"),
            ],
        )

    def test_every_alert_says_what_happened_and_what_to_do(self):
        rules = yaml.safe_load((STACK / "prometheus-alerts.yml").read_text())
        tested = yaml.safe_load((STACK / "prometheus-alerts.test.yml").read_text())
        covered = {
            case["alertname"]
            for test in tested["tests"]
            for case in test["alert_rule_test"]
        }
        names = []
        for group in rules["groups"]:
            for rule in group["rules"]:
                names.append(rule["alert"])
                self.assertIn(rule["labels"]["severity"], {"warning", "critical"})
                self.assertTrue(rule["annotations"]["summary"])
                self.assertTrue(rule["annotations"]["description"])
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual(covered, set(names))


if __name__ == "__main__":
    unittest.main()
