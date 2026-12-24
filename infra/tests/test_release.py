"""Release identity and readiness failures that public HTTP alone cannot detect."""

import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from jinja2 import Environment
from support import ROOT, ansible, fixture_release, load_script, run

application = load_script("check_application")
swarm = load_script("check_swarm")
release = load_script("pin_release")
EVIDENCE = {"artifacts": [{"name": "production-release", "expired": False}]}


class ReleaseTests(unittest.TestCase):
    def test_ci_completion_is_the_only_automatic_release_trigger(self):
        workflows = ROOT.parent / ".github/workflows"
        deployment = yaml.load(
            (workflows / "deploy-production.yml").read_text(), Loader=yaml.BaseLoader
        )
        trigger = deployment["on"]["workflow_run"]
        self.assertIn("completed", trigger["types"])
        self.assertIn("main", trigger["branches"])
        gate = yaml.load(
            (workflows / release.RELEASE_WORKFLOW).read_text(), Loader=yaml.BaseLoader
        )
        self.assertEqual(trigger["workflows"], [gate["name"]])

    def test_release_workflow_runs_on_every_main_push(self):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows" / release.RELEASE_WORKFLOW).read_text(),
            Loader=yaml.BaseLoader,
        )
        push = workflow["on"]["push"]
        self.assertIn("main", push["branches"])
        self.assertNotIn("paths", push)
        self.assertNotIn("paths-ignore", push)

    def test_latest_release_requires_ci_and_uses_main_commit_order(self):
        newest, eligible, older = (letter * 40 for letter in "abc")
        runs = [
            {
                "id": number,
                "run_attempt": 1,
                "head_sha": sha,
                "head_branch": "main",
                "event": "push",
                "status": "completed",
                "conclusion": "success",
            }
            for number, sha in enumerate((newest, eligible, older), start=1)
        ]
        # A later failed run invalidates the older success on the newest commit.
        runs.append(runs[0] | {"id": 4, "conclusion": "failure"})
        responses = [
            [{"sha": sha} for sha in (newest, eligible, older)],
            {"workflow_runs": runs},
            EVIDENCE,
        ]
        with (
            patch.object(release, "github", side_effect=responses) as github,
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(release.select_revision("latest"), eligible)
        self.assertEqual(github.call_count, 3)
        self.assertIn(
            f"actions/workflows/{release.RELEASE_WORKFLOW}/runs?branch=main&event=push",
            github.call_args_list[1].args[0],
        )
        self.assertEqual(
            github.call_args_list[2].args[0],
            "actions/runs/2/artifacts?name=production-release",
        )

    def test_a_successful_run_without_release_evidence_is_not_a_release(self):
        # A documentation-only CI run succeeds without rehearsing or publishing.
        docs_only, released = "a" * 40, "b" * 40
        runs = [
            {
                "id": number,
                "run_attempt": 1,
                "head_sha": sha,
                "head_branch": "main",
                "event": "push",
                "status": "completed",
                "conclusion": "success",
            }
            for number, sha in ((2, docs_only), (1, released))
        ]
        for missing in (
            {"artifacts": []},
            {"artifacts": [{"name": "production-release", "expired": True}]},
            {"artifacts": [{"name": "other", "expired": False}]},
        ):
            with self.subTest(artifacts=missing):
                with (
                    patch.object(
                        release,
                        "github",
                        side_effect=[
                            [{"sha": docs_only}, {"sha": released}],
                            {"workflow_runs": runs},
                            missing,
                            EVIDENCE,
                        ],
                    ),
                    redirect_stderr(StringIO()),
                ):
                    self.assertEqual(release.select_revision("latest"), released)
                with (
                    patch.object(
                        release,
                        "github",
                        side_effect=[
                            {"status": "ahead"},
                            {"workflow_runs": runs[:1]},
                            missing,
                        ],
                    ),
                    self.assertRaisesRegex(ValueError, "release evidence"),
                ):
                    release.select_revision(docs_only)

    def test_explicit_rollback_requires_a_successful_main_push_run(self):
        revision = "a" * 40
        successful_run = {
            "id": 1,
            "run_attempt": 1,
            "head_sha": revision,
            "head_branch": "main",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
        }
        with patch.object(
            release,
            "github",
            side_effect=[
                {"status": "ahead"},
                {"workflow_runs": [successful_run]},
                EVIDENCE,
            ],
        ) as github:
            self.assertEqual(release.select_revision(revision), revision)
        self.assertEqual(github.call_count, 3)
        self.assertIn(f"head_sha={revision}", github.call_args_list[1].args[0])
        for changes in (
            {"status": "in_progress", "conclusion": None},
            {"conclusion": "failure"},
            {"event": "pull_request"},
            {"head_branch": "feature"},
            {"head_sha": "b" * 40},
        ):
            with (
                self.subTest(changes=changes),
                patch.object(
                    release,
                    "github",
                    side_effect=[
                        {"status": "ahead"},
                        {"workflow_runs": [successful_run | changes]},
                    ],
                ),
                self.assertRaisesRegex(ValueError, "No eligible release"),
            ):
                release.select_revision(revision)

    def test_release_selection_fails_closed(self):
        with patch.object(release, "github") as github:
            with self.assertRaisesRegex(ValueError, "full lowercase commit SHA"):
                release.select_revision("main&status=success")
            github.assert_not_called()
        with (
            patch.object(
                release,
                "github",
                side_effect=[[{"sha": "a" * 40}], {"workflow_runs": []}],
            ),
            self.assertRaisesRegex(ValueError, "No eligible release"),
        ):
            release.select_revision("latest")

    def test_stdout_uses_tested_digests_without_resolving_mutable_tags(self):
        document = json.loads(release.RELEASE.read_text())
        tested = deepcopy(document["release"])
        tested["application_revision"] = "a" * 40
        for name in release.APPLICATION_IMAGES:
            repository = tested["images"][name].split("@", 1)[0].rsplit(":", 1)[0]
            tested["images"][name] = repository + "@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "release.yml"
            original = json.dumps(document)
            manifest.write_text(original)
            output = StringIO()
            with (
                patch.object(release, "RELEASE", manifest),
                patch.object(sys, "argv", ["pin_release.py", "--stdout"]),
                patch.object(release, "select_revision", return_value="a" * 40),
                patch.object(release, "tested_release", return_value=tested),
                patch.object(release, "pin") as pin,
                redirect_stdout(output),
            ):
                release.main()
            self.assertEqual(json.loads(output.getvalue())["release"], tested)
            pin.assert_not_called()
            self.assertEqual(manifest.read_text(), original)
            with (
                patch.object(release, "RELEASE", manifest),
                patch.object(sys, "argv", ["pin_release.py"]),
                patch.object(release, "select_revision", return_value="a" * 40),
                patch.object(
                    release,
                    "tested_release",
                    side_effect=ValueError("missing tested artifact"),
                ),
                self.assertRaisesRegex(ValueError, "missing tested artifact"),
            ):
                release.main()
            self.assertEqual(manifest.read_text(), original)

    def test_tested_artifact_requires_matching_images_and_latest_main_run(self):
        revision = "a" * 40
        document = {"release": fixture_release()}
        document["release"]["application_revision"] = revision
        successful = {
            "id": 10,
            "run_attempt": 1,
            "head_sha": revision,
            "head_branch": "main",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
        }

        def download(args, **kwargs):
            self.assertEqual(args[:4], ["gh", "run", "download", "10"])
            Path(args[-1], "production-release.json").write_text(json.dumps(document))

        with (
            patch.object(
                release, "github", return_value={"workflow_runs": [successful]}
            ),
            patch.object(release.subprocess, "run", side_effect=download),
            patch.object(
                release,
                "inspect",
                return_value={
                    "architecture": "amd64",
                    "config": {
                        "Labels": {"org.opencontainers.image.revision": revision}
                    },
                },
            ) as inspect,
        ):
            self.assertEqual(release.tested_release(revision), document["release"])
            self.assertEqual(inspect.call_count, len(release.APPLICATION_IMAGES))
            for call in inspect.call_args_list:
                self.assertRegex(call.args[0], r"@sha256:[0-9a-f]{64}$")
            original = deepcopy(document)
            changes = [
                ("revision", "b" * 40),
                (
                    "frontend",
                    "ghcr.io/aberrated-systems/off-key-frontend:latest",
                ),
                ("core", "ghcr.io/attacker/core@sha256:" + "b" * 64),
                (
                    "core",
                    "ghcr.io/aberrated-systems/off-key-core:latest",
                ),
                (
                    "postgres",
                    original["release"]["images"]["postgres"].split("@", 1)[0]
                    + "@sha256:"
                    + "b" * 64,
                ),
            ]
            for name, value in changes:
                with (
                    self.subTest(change=name, value=value),
                    self.assertRaises(ValueError),
                ):
                    document = deepcopy(original)
                    if name == "revision":
                        document["release"]["application_revision"] = value
                    else:
                        document["release"]["images"][name] = value
                    release.tested_release(revision)
            document = deepcopy(original)
            with (
                patch.object(
                    release, "inspect", return_value={"architecture": "amd64"}
                ),
                self.assertRaisesRegex(ValueError, "belongs to"),
            ):
                release.tested_release(revision)
            for changes in (
                {"run_attempt": 2, "status": "in_progress", "conclusion": None},
                {"id": 11, "conclusion": "failure"},
                {"id": 11, "conclusion": "cancelled"},
            ):
                with (
                    self.subTest(run=changes),
                    patch.object(
                        release,
                        "github",
                        return_value={
                            "workflow_runs": [successful, successful | changes]
                        },
                    ),
                    self.assertRaisesRegex(ValueError, "No successful"),
                ):
                    release.tested_release(revision)

    def test_selected_release_reaches_workers_in_later_plays(self):
        document = json.loads(release.RELEASE.read_text())
        document["release"]["application_revision"] = "a" * 40
        document["release"]["images"]["mqtt_radar"] = "example/radar@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "infra/ansible").mkdir(parents=True)
            (root / "infra/scripts").mkdir()
            (root / "bin").mkdir()
            (root / ".gitignore").write_text("selections\ndocker-config-path\n")
            (root / "infra/scripts/pin_release.py").write_text(
                "import base64, json, os, pathlib, sys\n"
                "assert sys.argv[1:] == ['latest', '--stdout']\n"
                "config = json.loads(pathlib.Path(os.environ['DOCKER_CONFIG'], 'config.json').read_text())\n"
                "assert base64.b64decode(config['auths']['ghcr.io']['auth']) == b'fixture:fixture-token'\n"
                "assert pathlib.Path(os.environ['DOCKER_CONFIG'], 'config.json').stat().st_mode & 0o777 == 0o600\n"
                f"pathlib.Path({str(root / 'docker-config-path')!r}).write_text(os.environ['DOCKER_CONFIG'])\n"
                "if os.environ.get('RELEASE_FIXTURE_FAIL'): sys.exit('fixture registry failure')\n"
                f"with pathlib.Path({str(root / 'selections')!r}).open('a') as log: log.write('selected\\n')\n"
                "document = " + repr(document) + "\n"
                "import subprocess\n"
                "document['release']['application_revision'] = subprocess.check_output(['git', '-C', str(pathlib.Path(__file__).parents[2]), 'rev-parse', 'HEAD'], text=True).strip()\n"
                "print(json.dumps(document))\n"
            )
            docker = root / "bin/docker"
            docker.write_text(
                f"#!{sys.executable}\nimport sys\n"
                "assert sys.argv[1:4] == ['service', 'inspect', 'off-key_frontend']\n"
                f"print({document['release']['images']['frontend']!r})\n"
            )
            docker.chmod(0o755)
            inventory = root / "inventory.yml"
            inventory.write_text(
                yaml.safe_dump(
                    {
                        "all": {
                            "vars": {
                                "ansible_connection": "local",
                                "ansible_python_interpreter": sys.executable,
                                "ghcr_username": "fixture",
                                "ghcr_token": "fixture-token",
                            },
                            "children": {
                                "swarm_manager": {
                                    "hosts": {"manager1": {}, "manager2": {}}
                                },
                                "swarm_backend": {"hosts": {"worker": {}}},
                            },
                        }
                    }
                )
            )
            variables = [
                str(release.RELEASE),
                str(ROOT / "ansible/inventories/prod/group_vars/all/vars.yml"),
            ]
            playbook = root / "infra/ansible/test.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "swarm_manager",
                            "gather_facts": False,
                            "become": False,
                            "any_errors_fatal": True,
                            "vars_files": variables,
                            "tasks": [
                                {
                                    "include_tasks": str(
                                        ROOT
                                        / "ansible/roles/stack_prepare/tasks/release.yml"
                                    )
                                },
                            ],
                        },
                        {
                            "hosts": "all",
                            "gather_facts": False,
                            "become": False,
                            "vars_files": variables,
                            "tasks": [
                                {
                                    "assert": {
                                        "that": [
                                            "release.application_revision == hostvars['manager1'].infrastructure_revision.stdout",
                                            f"mqtt_radar_image == '{document['release']['images']['mqtt_radar']}'",
                                        ]
                                    }
                                }
                            ],
                        },
                    ]
                )
            )
            run("git", "init", "-q", cwd=root)
            run("git", "add", ".", cwd=root)
            run(
                "git",
                "-c",
                "user.name=Release Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "test fixture",
                cwd=root,
            )
            env = os.environ | {
                "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                "ANSIBLE_CONFIG": str(ROOT / "ansible/ansible.cfg"),
                "OFFKEY_RELEASE_REVISION": "latest",
            }
            ansible("playbook", "-i", str(inventory), str(playbook), env=env)
            self.assertEqual((root / "selections").read_text(), "selected\n")
            self.assertFalse(Path((root / "docker-config-path").read_text()).exists())
            failed = ansible(
                "playbook",
                "-i",
                str(inventory),
                str(playbook),
                env=env | {"RELEASE_FIXTURE_FAIL": "1"},
                check=False,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("fixture registry failure", failed.stdout)
            self.assertNotIn("PLAY [all]", failed.stdout)
            self.assertNotIn("fixture-token", failed.stdout + failed.stderr)
            self.assertFalse(Path((root / "docker-config-path").read_text()).exists())

    def test_only_a_reset_of_this_stack_discards_a_different_interrupted_release(
        self,
    ):
        names = {
            "Check for a pending production operation",
            "Read the pending operation",
            "Require recovery of a different interrupted release",
        }
        tasks = [
            task
            for task in yaml.safe_load(
                (ROOT / "ansible/roles/stack_prepare/tasks/release.yml").read_text()
            )
            if task.get("name") in names
        ]
        self.assertEqual(len(tasks), 3)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "release-maintenance.json").write_text(
                json.dumps({"revision": "b" * 40})
            )
            for reset, passes in (
                ("", False),
                ("off-key-demo", False),
                ("off-key", True),
            ):
                with self.subTest(reset=reset):
                    playbook = root / "guard.yml"
                    playbook.write_text(
                        yaml.safe_dump(
                            [
                                {
                                    "hosts": "localhost",
                                    "gather_facts": False,
                                    "become": False,
                                    "vars": {
                                        "stack_name": "off-key",
                                        "stack_dir": str(root),
                                        "release_reset_database": reset,
                                        "release": {"application_revision": "a" * 40},
                                    },
                                    "tasks": tasks,
                                }
                            ]
                        )
                    )
                    result = ansible(
                        "playbook",
                        "-i",
                        "localhost,",
                        "-c",
                        "local",
                        str(playbook),
                        check=False,
                    )
                    self.assertEqual(result.returncode == 0, passes, result.stdout)

    def test_an_unreadable_frontend_service_names_its_cause(self):
        names = [
            "Require the deploy user to reach Docker on the Swarm manager",
            "Require the inventory's manager to be a Swarm manager",
            "Require the deployed frontend image to be readable",
        ]
        tasks = [
            task
            for task in yaml.safe_load(
                (ROOT / "ansible/roles/stack_prepare/tasks/release.yml").read_text()
            )
            if task.get("name") in names
        ]
        self.assertEqual([task["name"] for task in tasks], names)
        with patch.dict(
            sys.modules, {"check_application": load_script("check_application")}
        ):
            failed_tasks = load_script("failed_tasks").failed_tasks
        cases = (
            (0, "", []),
            (1, "Error response from daemon: No such service: off-key_frontend", []),
            (
                1,
                "permission denied while trying to connect to the Docker daemon socket",
                names[:1],
            ),
            (
                1,
                "Cannot connect to the Docker daemon at unix:///var/run/docker.sock.",
                names[:1],
            ),
            (
                1,
                "Error response from daemon: This node is not a swarm manager.",
                names[1:2],
            ),
            (1, "Error response from daemon: something else", names[2:]),
        )
        with tempfile.TemporaryDirectory() as directory:
            playbook = Path(directory) / "read.yml"
            for rc, stderr, expected in cases:
                with self.subTest(stderr=stderr):
                    playbook.write_text(
                        yaml.safe_dump(
                            [
                                {
                                    "hosts": "localhost",
                                    "gather_facts": False,
                                    "become": False,
                                    "vars": {
                                        "deployed_frontend": {
                                            "rc": rc,
                                            "stderr": stderr,
                                        }
                                    },
                                    "tasks": tasks,
                                }
                            ]
                        )
                    )
                    result = ansible(
                        "playbook",
                        "-i",
                        "localhost,",
                        "-c",
                        "local",
                        str(playbook),
                        check=False,
                    )
                    self.assertEqual(
                        failed_tasks(result.stdout.splitlines()),
                        expected,
                        result.stdout,
                    )

    def test_readiness_tasks_are_valid_jinja_templates(self):
        for name in (
            "verify.yml",
            "public_routes.yml",
            "application_readiness.yml",
            "application_readiness_attempt.yml",
        ):
            with self.subTest(name=name):
                Environment().parse(
                    (ROOT / "ansible/roles/stack_deploy/tasks" / name).read_text()
                )

    def test_replaced_services_stop_right_before_the_release_applies(self):
        # A successor such as a node identity must never start beside the
        # service it replaces, so nothing may run between the two steps.
        tasks = yaml.safe_load(
            (ROOT / "ansible/roles/stack_deploy/tasks/main.yml").read_text()
        )
        full_cutover = next(step for step in tasks if "block" in step)
        self.assertIn("not", full_cutover["when"])
        included = [step.get("include_tasks") for step in full_cutover["block"]]
        position = included.index("replaced.yml")
        self.assertEqual(included[position + 1], "apply.yml")
        self.assertNotIn("apply.yml", included[:position])
        replaced = yaml.safe_load(
            (ROOT / "ansible/roles/stack_deploy/tasks/replaced.yml").read_text()
        )
        self.assertEqual(
            [step["name"] for step in replaced],
            [
                "Name the services this release removes",
                "List production stack services before replacing any",
                "Find replaced services that still exist",
                "Scale replaced services to zero",
                "Wait until the manager reports no live task of a replaced service",
                "Remove services a successor in this release replaces",
                "Confirm no container of a replaced service is left on any node",
            ],
        )
        Environment().parse(
            (ROOT / "ansible/roles/stack_deploy/tasks/replaced.yml").read_text()
        )

    def test_retired_services_are_gone_before_backend_convergence(self):
        # Backend convergence rejects any stack service the model does not
        # describe, so a service the release retires must be removed before it.
        tasks_dir = ROOT / "ansible/roles/stack_deploy/tasks"
        tasks = yaml.safe_load((tasks_dir / "main.yml").read_text())
        full_cutover = next(step for step in tasks if "block" in step)
        included = [step.get("include_tasks") for step in full_cutover["block"]]
        after_apply = [
            name for name in included[included.index("apply.yml") + 1 :] if name
        ]

        def removes_services(steps):
            return any(
                step.get("command", {}).get("argv", [])[:3]
                == ["docker", "service", "rm"]
                for step in steps
            )

        for name in after_apply:
            with self.subTest(name=name):
                self.assertFalse(
                    removes_services(yaml.safe_load((tasks_dir / name).read_text()))
                )
        replaced = yaml.safe_load((tasks_dir / "replaced.yml").read_text())
        self.assertTrue(removes_services(replaced))
        retired = next(
            step["set_fact"]["stack_removed_services"]
            for step in replaced
            if "stack_removed_services" in step.get("set_fact", {})
        )
        for service in (
            "api",
            "tactic",
            "db-sync",
            "emqx-main",
            "mqtt-proxy",
            "landing",
            "docs",
            "dojo-worker",
        ):
            with self.subTest(service=service):
                self.assertIn(f"'{service}'", retired)

    def test_release_preflights_run_on_a_target_image_replica_before_monitors_stop(
        self,
    ):
        # The running pool runs the previous RADAR image, so it can never claim
        # a preflight pinned to the target image.
        tasks = yaml.safe_load(
            (ROOT / "ansible/roles/stack_deploy/tasks/maintenance.yml").read_text()
        )
        actions = [
            step.get("vars", {}).get("monitor_action")
            for step in tasks
            if step.get("include_tasks") == "monitor_job.yml"
        ]
        self.assertNotIn("capture", actions)
        preflight = next(step for step in tasks if "always" in step)
        names = [step["name"] for step in preflight["block"]]
        self.assertEqual(names[-1], "Stop active monitors with a durable restart plan")
        replica = next(step for step in preflight["block"] if "command" in step)
        argv = replica["command"]["argv"]
        self.assertIn("mqtt_radar_image", argv)
        self.assertIn("off_key_radar.pool", argv)
        self.assertIn("RADAR_POOL_KINDS': 'preflight'", str(preflight["block"]))
        removal = preflight["always"][0]["command"]["argv"]
        self.assertEqual(removal[:3], ["docker", "rm", "--force"])
        Environment().parse(
            (ROOT / "ansible/roles/stack_deploy/tasks/maintenance.yml").read_text()
        )

    def test_a_release_removes_the_swarm_services_of_pre_pool_monitors(self):
        # TACTIC has no Docker access, so only the release can remove them;
        # monitors restart on the pool after the release applies.
        tasks = yaml.safe_load(
            (ROOT / "ansible/roles/stack_deploy/tasks/main.yml").read_text()
        )
        full_cutover = next(step for step in tasks if "block" in step)
        included = [step.get("include_tasks") for step in full_cutover["block"]]
        position = included.index("tactic_workers_retire.yml")
        self.assertEqual(included[position - 1], "maintenance.yml")
        self.assertLess(position, included.index("apply.yml"))
        retire = yaml.safe_load(
            (
                ROOT / "ansible/roles/stack_deploy/tasks/tactic_workers_retire.yml"
            ).read_text()
        )
        self.assertEqual(retire[0]["include_tasks"], "stack_workers.yml")
        # Before apply: backend convergence rejects the leftover proxy.
        self.assertIn("_socket-proxy", retire[2]["set_fact"]["pre_pool_services"])
        self.assertIn("'docker', 'service', 'rm'", retire[3]["command"]["argv"])
        apply = (ROOT / "ansible/roles/stack_deploy/tasks/apply.yml").read_text()
        # A removed service is never scaled back up.
        self.assertIn("name not in (pre_pool_services | default([]))", apply)

    def test_application_setup_runs_after_the_release_completes(self):
        # Catalogue writes are fenced while a release is open, and a step that
        # always fails inside the release would leave it unrecoverable by retry.
        tasks = yaml.safe_load(
            (ROOT / "ansible/roles/stack_deploy/tasks/verify.yml").read_text()
        )
        release_steps, *setup = tasks
        self.assertEqual(
            [
                step["name"]
                for step in release_steps["block"]
                if step["name"]
                in {
                    "End application maintenance after successful verification",
                    "Record the successfully verified release",
                    "Remove the completed release operation record",
                }
            ],
            [
                "End application maintenance after successful verification",
                "Record the successfully verified release",
                "Remove the completed release operation record",
            ],
        )
        self.assertNotIn("bootstrap", json.dumps(release_steps))
        # The public demo's sources come after its administrator, and only there.
        self.assertEqual(
            [step["include_tasks"] for step in setup],
            ["bootstrap_admin.yml", "bootstrap_demo.yml"],
        )
        self.assertIn("demo_mode", setup[1]["when"])

    def test_platform_pin_resolves_the_requested_tag_and_rejects_bad_digests(self):
        digest = "sha256:" + "b" * 64
        with patch.object(
            release, "inspect", return_value={"digest": digest}
        ) as inspect:
            self.assertEqual(
                release.pin("registry:5000/api:test"),
                f"registry:5000/api:test@{digest}",
            )
            inspect.assert_called_once_with("registry:5000/api:test", "Manifest")
        with (
            patch.object(release, "inspect", return_value={"digest": "broken"}),
            self.assertRaises(ValueError),
        ):
            release.pin("example:latest")

    def test_candidates_use_the_build_digest_and_verify_its_proven_revision(self):
        digest = "sha256:" + "c" * 64
        reference = "ghcr.io/example/api:latest"
        pinned = f"ghcr.io/example/api@{digest}"
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"RUNNER_TEMP": directory}),
        ):
            path = Path(directory) / "published/mqtt-radar.digest"
            path.parent.mkdir()
            path.write_text(digest + "\n")
            for source in ("a" * 40, "b" * 40):
                image = {
                    "architecture": "amd64",
                    "config": {"Labels": {"org.opencontainers.image.revision": source}},
                }
                with patch.object(release, "inspect", return_value=image) as inspect:
                    self.assertEqual(
                        release.published_image("mqtt_radar", reference, source), pinned
                    )
                    inspect.assert_called_once_with(pinned, "Image")
                    with self.assertRaisesRegex(ValueError, "belongs to"):
                        release.published_image("mqtt_radar", reference, "d" * 40)
            with patch.object(release, "inspect") as inspect:
                for bad in (
                    "",
                    "sha256:abc",
                    digest + "\n" + digest,
                    "other@" + digest,
                ):
                    path.write_text(bad)
                    with self.assertRaises(ValueError):
                        release.published_image("mqtt_radar", reference, "a" * 40)
                path.unlink()
                with self.assertRaises(FileNotFoundError):
                    release.published_image("mqtt_radar", reference, "a" * 40)
                inspect.assert_not_called()

    def test_convergence_probe_reaches_docker_with_supported_cli_options(self):
        # Exercise the real CLI parser without connecting to any Docker daemon.
        with tempfile.TemporaryDirectory() as directory:
            socket = Path(directory) / "absent-docker.sock"
            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith("DOCKER_")
            }
            env["DOCKER_CONFIG"] = directory
            env["DOCKER_HOST"] = f"unix://{socket}"
            result = run(
                sys.executable,
                str(ROOT / "scripts/check_swarm.py"),
                "off-key-test",
                "{}",
                env=env,
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("unknown flag", result.stderr)
        self.assertIn(str(socket), result.stderr)

    def test_convergence_rejects_rollback_missing_tasks_and_wrong_release(self):
        image = "example/api@sha256:" + "b" * 64
        service = {
            "Spec": {
                "Name": "off-key_api",
                "Mode": {"Replicated": {"Replicas": 1}},
                "TaskTemplate": {"ContainerSpec": {"Image": image}},
            },
            "UpdateStatus": {"State": "completed"},
        }
        replicas = {"off-key_api": "1/1"}
        expected = {"off-key_api": {"image": image, "replicas": 1}}
        swarm.check_services([service], expected, replicas)
        for changes in ({"UpdateStatus": {"State": "rollback_completed"}},):
            with self.assertRaises(ValueError):
                swarm.check_services([service | changes], expected, replicas)
        with self.assertRaisesRegex(ValueError, "tasks running"):
            swarm.check_services([service], expected, {"off-key_api": "0/1"})
        with self.assertRaisesRegex(ValueError, "intended release"):
            swarm.check_services(
                [service],
                {"off-key_api": {"image": "other@sha256:" + "c" * 64, "replicas": 1}},
                replicas,
            )
        with self.assertRaises(ValueError):
            swarm.check_services([], expected, {})

    def test_convergence_accepts_a_node_agent_on_every_eligible_node(self):
        image = "example/alloy@sha256:" + "d" * 64
        service = {
            "Spec": {
                "Name": "off-key_alloy",
                "Mode": {"Global": {}},
                "TaskTemplate": {"ContainerSpec": {"Image": image}},
            }
        }
        expected = {"off-key_alloy": {"image": image, "replicas": swarm.GLOBAL}}
        swarm.check_services([service], expected, {"off-key_alloy": "3/3"})
        for partial in ("2/3", "0/0"):
            with self.assertRaisesRegex(ValueError, "node tasks running"):
                swarm.check_services([service], expected, {"off-key_alloy": partial})
        replicated = deepcopy(service)
        replicated["Spec"]["Mode"] = {"Replicated": {"Replicas": 1}}
        with self.assertRaisesRegex(ValueError, "node tasks running"):
            swarm.check_services([replicated], expected, {"off-key_alloy": "1/1"})

    def test_convergence_requires_the_exact_service_image_and_replica_plan(self):
        images = {
            "api": "example/api@sha256:" + "a" * 64,
            "frontend": "example/frontend@sha256:" + "b" * 64,
        }
        expected = {
            f"off-key_{name}": {"image": image, "replicas": 1}
            for name, image in images.items()
        }
        services = [
            {
                "Spec": {
                    "Name": name,
                    "Mode": {"Replicated": {"Replicas": 1}},
                    "TaskTemplate": {"ContainerSpec": {"Image": target["image"]}},
                }
            }
            for name, target in expected.items()
        ]
        replicas = dict.fromkeys(expected, "1/1")
        swarm.check_services(services, expected, replicas)
        with self.assertRaisesRegex(ValueError, "missing=.*off-key_frontend"):
            swarm.check_services(services[:1], expected, replicas)
        swapped = deepcopy(services)
        swapped[0]["Spec"]["TaskTemplate"]["ContainerSpec"]["Image"] = images[
            "frontend"
        ]
        with self.assertRaisesRegex(ValueError, "off-key_api.*image"):
            swarm.check_services(swapped, expected, replicas)
        with self.assertRaisesRegex(ValueError, "expected 1"):
            swarm.check_services(services, expected, replicas | {"off-key_api": "0/0"})
        extra = deepcopy(services[0])
        extra["Spec"]["Name"] = "off-key_orphan"
        with self.assertRaisesRegex(ValueError, "unexpected=.*off-key_orphan"):
            swarm.check_services(services + [extra], expected, replicas)

    def test_new_database_needs_no_catalog_row_before_the_first_ui_save(self):
        snapshot = SimpleNamespace(
            revision=0,
            catalog=SimpleNamespace(
                document=SimpleNamespace(connections=[]),
                streams=lambda **kwargs: [],
            ),
            collection={},
            ingress={},
        )
        self.assertEqual(
            application.check_collection(snapshot, datetime.now(UTC)),
            {"revision": 0, "selected_sensors": 0},
        )
        snapshot.revision = 1
        with self.assertRaisesRegex(ValueError, "not applied"):
            application.check_collection(snapshot, datetime.now(UTC))

    def test_generic_readiness_checks_the_active_workers_and_selected_subscriptions(
        self,
    ):
        now = datetime.now(UTC)
        selected = [
            SimpleNamespace(source_id="broker"),
            SimpleNamespace(source_id="broker"),
        ]
        snapshot = SimpleNamespace(
            revision=9,
            catalog=SimpleNamespace(
                document=SimpleNamespace(
                    connections=[
                        SimpleNamespace(
                            id="broker", label="Lab", host="source-broker", port=1883
                        )
                    ]
                ),
                streams=lambda **kwargs: selected,
            ),
            collection={
                "revision": 9,
                "status": "applied",
                "checked_at": now.isoformat(),
            },
            ingress={
                "revision": 9,
                "status": "applied",
                "checked_at": now.isoformat(),
                "sources": {"broker": {"state": "connected", "message": None}},
            },
        )
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(
                application.check_collection(snapshot, now),
                {"revision": 9, "selected_sensors": 2},
            )
        self.assertEqual(output.getvalue(), "")
        # A broker that is still connecting, unreachable or refusing us is the
        # broker's state, not the release's: it is reported and never holds a release.
        for phase in ("connecting", "waiting", "reconnecting", "error"):
            snapshot.ingress["sources"]["broker"] |= {
                "state": phase,
                "message": "The broker rejected the connection credentials.",
            }
            with redirect_stdout(StringIO()) as output:
                application.check_collection(snapshot, now)
            self.assertEqual(output.getvalue().count("WARNING:"), 1)
            self.assertIn(f"Lab (source-broker:1883) is {phase}", output.getvalue())
        snapshot.ingress["sources"]["broker"]["state"] = "blocked"
        with self.assertRaisesRegex(ValueError, "operator configuration"):
            application.check_collection(snapshot, now)
        for phase in ("disconnected", None):
            snapshot.ingress["sources"]["broker"]["state"] = phase
            with self.assertRaisesRegex(ValueError, "no applied ingress route"):
                application.check_collection(snapshot, now)
        del snapshot.ingress["sources"]["broker"]
        with self.assertRaisesRegex(ValueError, "no applied ingress route"):
            application.check_collection(snapshot, now)
        snapshot.ingress["sources"]["broker"] = {"state": "connected", "message": None}
        with self.assertRaisesRegex(ValueError, "disabled"):
            application.check_collection(snapshot, now, ingress_enabled=False)
        for worker in ("collection", "ingress"):
            for changes in (
                {"revision": 8},
                {"status": "error"},
                {"checked_at": (now - timedelta(seconds=31)).isoformat()},
            ):
                broken = deepcopy(snapshot)
                setattr(broken, worker, getattr(broken, worker) | changes)
                with self.assertRaises(ValueError):
                    application.check_collection(broken, now)
        selected.clear()
        snapshot.ingress["sources"] = {}
        self.assertEqual(application.check_collection(snapshot, now)["revision"], 9)
        snapshot.ingress["status"] = "error"
        with self.assertRaises(ValueError):
            application.check_collection(snapshot, now)

    def test_readiness_failures_name_a_public_check_and_keep_details_private(self):
        now = datetime.now(UTC)
        broker = SimpleNamespace(
            id="broker", label="Lab", host="source-broker", port=1883
        )
        snapshot = SimpleNamespace(
            revision=9,
            catalog=SimpleNamespace(
                document=SimpleNamespace(connections=[broker]),
                streams=lambda **kwargs: [SimpleNamespace(source_id="broker")],
            ),
            collection={
                "revision": 9,
                "status": "applied",
                "checked_at": now.isoformat(),
            },
            ingress={
                "revision": 9,
                "status": "applied",
                "checked_at": now.isoformat(),
                "sources": {"broker": {"state": "blocked"}},
            },
        )
        stale = (now - timedelta(seconds=31)).isoformat()
        cases = {
            "broker access": ("ingress", {}),
            "collection revision": ("collection", {"revision": 8}),
            "ingress heartbeat": ("ingress", {"checked_at": stale}),
            "collection heartbeat": ("collection", {"checked_at": ""}),
        }
        for check, (worker, changes) in cases.items():
            broken = deepcopy(snapshot)
            setattr(broken, worker, getattr(broken, worker) | changes)
            with (
                self.subTest(check=check),
                self.assertRaises(application.NotReady) as failure,
            ):
                application.check_collection(broken, now)
            line = application.report(failure.exception)
            self.assertEqual(line, f"Failed readiness check: {check}")
            self.assertNotIn("source-broker", line)
            self.assertNotIn("Lab", line)
        snapshot.ingress["sources"] = {}
        with self.assertRaises(application.NotReady) as failure:
            application.check_collection(snapshot, now)
        self.assertEqual(failure.exception.check, "broker route")
        self.assertIn("Lab (source-broker:1883)", str(failure.exception))
        self.assertEqual(
            application.report(TimeoutError()), "Failed readiness check: probe timeout"
        )
        self.assertEqual(
            application.report(OSError("db-sync refused")),
            "Failed readiness check: probe error",
        )
        self.assertEqual(
            set(application.probe_endpoints({})), set(application.ENDPOINTS)
        )
        # Outside a deployed container the probe cannot import the application.
        result = run(sys.executable, ROOT / "scripts/check_application.py", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            result.stdout.splitlines()[-1], "Failed readiness check: probe error"
        )
