"""Rehearsal endpoints must allow the production service's rolling updates."""

import unittest
from copy import deepcopy

import yaml
from support import ROOT
from swarm_smoke import expose_rehearsal_ports


class RehearsalNetworkingTests(unittest.TestCase):
    def test_start_first_services_never_bind_host_ports_on_the_rehearsal_node(self):
        swarm = yaml.safe_load((ROOT / "stack/docker-compose.swarm.yml").read_text())[
            "services"
        ]
        services = {name: deepcopy(spec) for name, spec in swarm.items()}
        services["smtp-fixture"] = {}
        model = {"services": services}

        expose_rehearsal_ports(model)

        self.assertEqual(
            model["services"]["mqtt-radar"]["deploy"]["update_config"]["order"],
            "start-first",
        )
        for name, service in model["services"].items():
            if (
                service.get("deploy", {}).get("update_config", {}).get("order")
                == "start-first"
            ):
                self.assertFalse(
                    any(port["mode"] == "host" for port in service.get("ports", [])),
                    f"{name}: a start-first replacement cannot reserve the old task's host port",
                )
