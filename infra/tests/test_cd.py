"""Release triggers and private runner material use fail-closed trust boundaries."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from support import ROOT, ansible, load_script, run

release = load_script("pin_release")
with patch.dict(sys.modules, {"pin_release": release}):
    readiness = load_script("release_ready")
secrets = load_script("prepare_ci_secrets")


class CDTests(unittest.TestCase):
    def test_only_the_tailnet_check_can_omit_the_release_revision(self):
        for inputs in ({}, {"revision": ""}):
            with (
                self.subTest(inputs=inputs),
                self.assertRaisesRegex(ValueError, "revision"),
            ):
                readiness.candidate({"inputs": inputs}, "workflow_dispatch")
        revision = "a" * 40
        self.assertEqual(
            readiness.candidate(
                {"inputs": {"revision": revision}}, "workflow_dispatch"
            ),
            revision,
        )

    def test_the_tailnet_check_cannot_deploy_or_access_stack_configuration(self):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows/deploy-production.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        inputs = workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertIn("check-tailscale", inputs["action"]["options"])
        self.assertEqual(inputs["revision"]["required"], "false")
        jobs = workflow["jobs"]
        check = jobs["check-tailscale"]
        self.assertIn(f"github.repository == '{release.REPOSITORY}'", check["if"])
        self.assertIn("github.ref == 'refs/heads/main'", check["if"])
        self.assertIn("github.event_name == 'workflow_dispatch'", check["if"])
        self.assertIn("inputs.action == 'check-tailscale'", check["if"])
        self.assertIn("inputs.action != 'check-tailscale'", jobs["eligibility"]["if"])
        self.assertEqual(jobs["deploy"]["needs"], "eligibility")
        self.assertEqual(check["permissions"], {"id-token": "write"})
        self.assertEqual(
            check["environment"], {"name": "production", "deployment": "false"}
        )
        self.assertNotIn("env", check)
        (connect,) = check["steps"]
        self.assertNotIn("run", connect)
        self.assertTrue(connect["uses"].startswith("tailscale/github-action@"))
        self.assertEqual(
            set(connect["with"]), {"oauth-client-id", "audience", "tags", "use-cache"}
        )
        deploy = next(
            step
            for step in jobs["deploy"]["steps"]
            if step.get("uses") == connect["uses"]
        )
        self.assertEqual(connect["with"], deploy["with"])

    def test_only_main_pushes_from_this_repository_can_trigger_production(self):
        run = {
            "event": "push",
            "head_branch": "main",
            "head_sha": "a" * 40,
            "head_repository": {"full_name": release.REPOSITORY},
            "conclusion": "success",
        }
        self.assertEqual(
            readiness.candidate({"workflow_run": run}, "workflow_run"), "a" * 40
        )
        for changes in [
            {"event": "pull_request"},
            {"head_branch": "feature"},
            {"head_repository": {"full_name": "attacker/fork"}},
            {"conclusion": "failure"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                readiness.candidate({"workflow_run": run | changes}, "workflow_run")

    def test_superseded_releases_skip_and_failures_never_start_a_deploy(self):
        with (
            patch.object(readiness, "github", return_value={"sha": "b" * 40}),
            patch.object(readiness, "select_revision") as selector,
        ):
            self.assertFalse(readiness.ready("a" * 40, True))
            selector.assert_not_called()
        with (
            patch.object(readiness, "github", return_value={"sha": "a" * 40}),
            patch.object(
                readiness, "select_revision", side_effect=ValueError("pending")
            ),
        ):
            self.assertFalse(readiness.ready("a" * 40, True))
            self.assertFalse(readiness.ready("a" * 40, False))

    def test_latest_rerun_attempt_invalidates_an_older_success(self):
        run = {
            "id": 1,
            "run_attempt": 1,
            "head_sha": "a" * 40,
            "head_branch": "main",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
        }
        responses = [
            {"status": "identical"},
            {
                "workflow_runs": [
                    run,
                    run
                    | {"run_attempt": 2, "status": "in_progress", "conclusion": None},
                ]
            },
        ]
        with (
            patch.object(release, "github", side_effect=responses),
            self.assertRaises(ValueError),
        ):
            release.select_revision("a" * 40)

    def test_configuration_is_private_and_registry_token_overrides_recovery_pat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = Path.cwd()
            config = root / "infra/ansible/inventories/prod/group_vars/all"
            config.mkdir(parents=True)
            values = dict.fromkeys(secrets.files("prod"), "synthetic-value") | {
                "OFFKEY_PROD_VAULT": "$ANSIBLE_VAULT;1.1;AES256\nfixture",
                "OFFKEY_DEPLOY_DIRECTORY": str(root / "private"),
                "GITHUB_ACTOR": "fixture-owner",
                "GH_TOKEN": "fixture-short-lived-token",
            }
            try:
                os.chdir(root)
                with patch.dict(os.environ, values):
                    secrets.main()
                for path in (root / "private").iterdir():
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual((root / "private").stat().st_mode & 0o777, 0o700)
                self.assertTrue((config / "vault.yml").is_symlink())
                self.assertEqual(
                    json.loads((root / "private/registry.json").read_text()),
                    {
                        "ghcr_username": "fixture-owner",
                        "ghcr_token": "fixture-short-lived-token",
                    },
                )
            finally:
                os.chdir(original)

    def test_the_demo_reads_its_own_vault_and_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = Path.cwd()
            config = root / "infra/ansible/inventories/demo/group_vars/all"
            config.mkdir(parents=True)
            values = dict.fromkeys(secrets.files("demo"), "demo-value") | {
                "OFFKEY_DEMO_VAULT": "$ANSIBLE_VAULT;1.1;AES256\ndemo",
                "OFFKEY_PROD_VAULT": "$ANSIBLE_VAULT;1.1;AES256\nproduction",
                "OFFKEY_PROD_INVENTORY": "production-hosts",
                "OFFKEY_DEPLOY_DIRECTORY": str(root / "private"),
                "GITHUB_ACTOR": "fixture-owner",
                "GH_TOKEN": "fixture-token",
            }
            try:
                os.chdir(root)
                with patch.dict(os.environ, values):
                    secrets.main("demo")
                self.assertIn("demo", (config / "vault.yml").read_text())
                self.assertEqual(
                    (root / "infra/ansible/inventories/demo/hosts.yml").read_text(),
                    "demo-value\n",
                )
                self.assertFalse(
                    (root / "infra/ansible/inventories/prod/hosts.yml").exists()
                )
            finally:
                os.chdir(original)

    def test_a_demo_without_its_inventory_writes_no_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            values = dict.fromkeys(secrets.files("demo"), "fixture") | {
                "OFFKEY_DEMO_VAULT": "$ANSIBLE_VAULT;1.1;AES256\ndemo",
                "OFFKEY_DEMO_INVENTORY": "",
                "OFFKEY_DEPLOY_DIRECTORY": str(Path(directory) / "private"),
            }
            with patch.dict(os.environ, values), self.assertRaises(SystemExit):
                secrets.main("demo")
            self.assertFalse((Path(directory) / "private").exists())

    def test_materialized_configuration_never_dirties_the_release_checkout(self):
        # A release refuses uncommitted infrastructure changes, so every file
        # the workflow writes into the checkout must be ignored by git.
        written = [
            f"infra/ansible/inventories/{stack}/{name}"
            for stack in ("prod", "demo")
            for name in ("hosts.yml", "group_vars/all/vault.yml")
        ]
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", *written],
            cwd=ROOT.parent,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.stdout.split(), written)

    def test_missing_or_plaintext_vault_writes_no_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            values = dict.fromkeys(secrets.files("prod"), "fixture") | {
                "OFFKEY_DEPLOY_DIRECTORY": str(Path(directory) / "private")
            }
            with patch.dict(os.environ, values), self.assertRaises(SystemExit):
                secrets.main()
            self.assertFalse((Path(directory) / "private").exists())

    def test_release_job_preserves_literal_configuration_and_keeps_it_out_of_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            docker = root / "bin/docker"
            docker.write_text(
                f"#!{sys.executable}\nimport json, pathlib, sys\n"
                f"with pathlib.Path({str(root / 'arguments')!r}).open('a') as log: log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "print('CLI initialization')\n"
                "print(json.dumps({'phase': 'complete'}))\n"
            )
            docker.chmod(0o755)
            password = 'fixture=$literal"quoted\nsecond=line'
            playbook = root / "job.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "localhost",
                            "gather_facts": False,
                            "become": False,
                            "vars": {
                                "stack_name": "off-key",
                                "core_image": "fixture/core@sha256:abc",
                                "release": {"application_revision": "a" * 40},
                                "stack_compose_model": {
                                    "services": {
                                        "core": {
                                            "environment": {
                                                "POSTGRES_PASSWORD": password,
                                            }
                                        }
                                    }
                                },
                            },
                            "tasks": [
                                {
                                    "include_tasks": str(
                                        ROOT
                                        / "ansible/roles/stack_deploy/tasks/monitor_job.yml"
                                    ),
                                    "vars": {"monitor_action": "status"},
                                },
                                {
                                    "assert": {
                                        "that": "release_job_output.phase == 'complete'"
                                    }
                                },
                            ],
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
                env=os.environ
                | {
                    "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
                    "ANSIBLE_CONFIG": str(ROOT / "ansible/ansible.cfg"),
                },
            )
            arguments = json.loads((root / "arguments").read_text())
            self.assertIn(f"POSTGRES_PASSWORD={password}", arguments)
            # Monitor maintenance writes workload rows; it never reaches Docker.
            self.assertNotIn("docker.sock", " ".join(arguments))
            self.assertNotIn("--user", arguments)
            self.assertEqual(
                arguments[-4:],
                ["-m", "aberration_core.deployment", "status", "a" * 40],
            )
            self.assertNotIn(password, result.stdout + result.stderr)

    def test_releases_reuse_ssh_connections_and_report_their_slowest_tasks(self):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows/deploy-production.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        steps = [
            step
            for step in workflow["jobs"]["deploy"]["steps"]
            if "deploy.yml" in step.get("run", "")
        ]
        # Production and the public demo each release from one step.
        self.assertEqual(len(steps), 2)
        for step in steps:
            with self.subTest(step=step["name"]):
                # The variable replaces ansible.cfg's ssh_args entirely.
                arguments = step["env"]["ANSIBLE_SSH_ARGS"].split()
                for option in (
                    "ControlMaster=auto",
                    "ControlPersist=60s",
                    "StrictHostKeyChecking=yes",
                    "IdentitiesOnly=yes",
                ):
                    self.assertIn(option, arguments)
                self.assertEqual(
                    step["env"]["ANSIBLE_CALLBACKS_ENABLED"],
                    "ansible.posix.profile_tasks",
                )
                self.assertEqual(
                    step["run"].count('"$OFFKEY_RELEASE_TOOLS/task_timings.py"'), 2
                )

    def test_releases_report_with_this_workflows_tools_for_any_revision(self):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows/deploy-production.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        steps = workflow["jobs"]["deploy"]["steps"]
        names = [step.get("name", "") for step in steps]
        kept = names.index(
            "Keep this workflow's reporting tools apart from the release checkout"
        )
        release = names.index(
            "Check out the exact tested application and infrastructure commit"
        )
        # The release checkout replaces main's files; a retry of an SHA from before
        # a reporting tool existed must not fail a release that already succeeded.
        self.assertLess(kept, release)
        copied = set(re.findall(r"infra/\S+/([\w-]+\.(?:py|yml))", steps[kept]["run"]))
        # The probe defines the readiness check names the failed-task report allows.
        self.assertIn("check_application.py", copied)
        used = set()
        for step in steps[release:]:
            run = step.get("run", "")
            with self.subTest(step=step.get("name")):
                self.assertNotIn("../scripts/", run)
                used |= set(re.findall(r"\$OFFKEY_RELEASE_TOOLS/([\w.-]+)", run))
                for tool in copied:
                    if tool in run:
                        self.assertEqual(
                            run.count(tool), run.count(f"$OFFKEY_RELEASE_TOOLS/{tool}")
                        )
        # The retention playbook imports the inventory validation from beside it.
        self.assertEqual(
            used | {"check_application.py", "validate-inventory.yml"}, copied
        )

    def test_failed_releases_stay_visible_until_a_release_completes(self):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows/deploy-production.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        job = workflow["jobs"]["deploy"]
        self.assertEqual(job["permissions"]["issues"], "write")
        script = next(
            step
            for step in job["steps"]
            if step.get("name", "").startswith("Deploy only runtime changes")
        )["run"]
        self.assertIn('tee "$OFFKEY_RELEASE_OUTCOME/production.failed"', script)
        self.assertIn('touch "$OFFKEY_RELEASE_OUTCOME/production.released"', script)
        self.assertIn('--readiness "$readiness"', script)
        self.assertIn('-e "readiness_report_file=$readiness"', script)
        # A release's private log is kept after success and after failure.
        self.assertEqual(script.count('keep "$OFFKEY_DEPLOY_DIRECTORY/'), 2)
        alert = job["steps"][-1]
        # A demo release never opens or closes production's release issue.
        self.assertEqual(
            alert["if"],
            "always() && steps.release.outputs.ready == 'true' && env.STACK == 'prod'",
        )
        self.assertIn("release_alert.py", alert["run"])
        self.assertEqual(alert["env"]["JOB_STATUS"], "${{ job.status }}")

    def test_generic_failure_messages_do_not_recommend_a_refused_revision(self):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows/deploy-production.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        for step in workflow["jobs"]["deploy"]["steps"]:
            if "deploy.yml" in step.get("run", ""):
                with self.subTest(step=step["name"]):
                    self.assertNotIn("retry the attempted SHA", step["run"])
                    self.assertIn("release-maintenance.json", step["run"])

    def test_the_demo_releases_from_its_own_inventory_and_confirmation(self):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows/deploy-production.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        steps = {
            step.get("name", ""): step for step in workflow["jobs"]["deploy"]["steps"]
        }
        demo = steps["Deploy the public demo and verify it"]
        production = steps["Deploy only runtime changes and verify production"]
        self.assertIn("env.STACK == 'demo'", demo["if"])
        self.assertIn("env.STACK == 'prod'", production["if"])
        self.assertIn("-i inventories/demo/hosts.yml", demo["run"])
        self.assertIn('"$RESET_DATABASE" != off-key-demo', demo["run"])
        self.assertIn("bootstrap-demo.yml", demo["run"])
        self.assertNotIn("inventories/demo", production["run"])
        self.assertIn(
            'prepare_ci_secrets.py "$STACK"',
            steps["Create private deployment configuration"]["run"],
        )

    def test_a_green_main_releases_production_then_the_demo_on_separate_switches(
        self,
    ):
        workflow = yaml.load(
            (ROOT.parent / ".github/workflows/deploy-production.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        job = workflow["jobs"]["deploy"]
        strategy = job["strategy"]
        # Production goes first, one stack at a time, and a failure of either
        # never cancels the other.
        self.assertEqual(strategy["fail-fast"], "false")
        self.assertEqual(strategy["max-parallel"], "1")
        self.assertIn('\'["prod", "demo"]\'', strategy["matrix"]["stack"])
        self.assertIn("format('[\"{0}\"]', inputs.stack)", strategy["matrix"]["stack"])
        self.assertEqual(job["concurrency"]["group"], "offkey-production")
        self.assertEqual(job["env"]["STACK"], "${{ matrix.stack }}")
        steps = {step.get("name", ""): step for step in job["steps"]}
        gate = steps["Recheck eligibility after waiting for the deployment slot"]
        self.assertEqual(
            gate["env"]["DEMO_AUTO_DEPLOY_ENABLED"],
            "${{ vars.DEMO_AUTO_DEPLOY_ENABLED }}",
        )
        self.assertIn(
            'if [ "$STACK" = demo ]; then enabled=$DEMO_AUTO_DEPLOY_ENABLED; fi',
            gate["run"],
        )
        demo = steps["Deploy the public demo and verify it"]
        # An automatic run releases the demo only when its runtime files changed.
        self.assertIn(
            'elif [ "$GITHUB_EVENT_NAME" = workflow_run ] && ! demo_changed; then',
            demo["run"],
        )
        self.assertIn('deployment-needed.yml "${vault[@]}"', demo["run"])
        self.assertEqual(demo["env"]["ACTION"], "${{ inputs.action || 'deploy' }}")

    def test_runtime_diff_includes_component_changes(self):
        playbook = yaml.safe_load((ROOT / "ansible/deployment-needed.yml").read_text())
        argv = next(
            task["command"]["argv"]
            for play in playbook
            for task in play.get("tasks", [])
            if task.get("register") == "runtime_diff"
        )
        paths = argv[argv.index("--") :]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run("git", "init", "-q", cwd=root)
            host = root / "components/host/src/main.rs"
            wasm = root / "components/release/example.wasm"
            moved = wasm.with_name("old.wasm")
            deleted = wasm.with_name("removed.wasm")
            for path in (host, moved, deleted):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"old")
            run("git", "add", ".", cwd=root)
            base = run("git", "write-tree", cwd=root).stdout.strip()

            host.write_text("changed")
            wasm.write_bytes(b"new")
            (root / "docs").mkdir()
            moved.rename(root / "docs/example.wasm")
            deleted.unlink()
            (root / "docs/guide.md").write_text("documentation change")
            run("git", "add", "-A", cwd=root)
            diff = run(
                "git",
                "diff",
                "--cached",
                "--name-only",
                "--no-renames",
                base,
                *paths,
                cwd=root,
            )
            self.assertCountEqual(
                diff.stdout.splitlines(),
                [str(path.relative_to(root)) for path in (host, wasm, moved, deleted)],
            )

    def test_documentation_and_test_commits_cannot_hide_unreleased_runtime_changes(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            playbook = root / "infra/ansible/deployment-needed.yml"
            playbook.parent.mkdir(parents=True)
            playbook.write_text((ROOT / "ansible/deployment-needed.yml").read_text())
            (playbook.parent / "validate-inventory.yml").write_text(
                (ROOT / "ansible/validate-inventory.yml").read_text()
            )
            (root / "backend").mkdir()
            runtime = root / "backend/runtime.txt"
            runtime.write_text("old runtime\n")
            run("git", "init", "-q", cwd=root)
            run("git", "add", ".", cwd=root)
            commit = [
                "git",
                "-c",
                "user.name=Release Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qam",
            ]
            run(*commit, "initial release", cwd=root)
            initial = run("git", "rev-parse", "HEAD", cwd=root).stdout.strip()
            runtime.write_text("new runtime\n")
            run(*commit, "runtime change", cwd=root)
            runtime_revision = run("git", "rev-parse", "HEAD", cwd=root).stdout.strip()
            for path in (
                "docs/guide.md",
                "docs/overrides/main.html",
                "dev/docs/llms.py",
                "requirements-docs.txt",
                "zensical.toml",
                "sites/docs/build.py",
                "sites/landing/landing.html.j2",
            ):
                page = root / path
                page.parent.mkdir(parents=True, exist_ok=True)
                page.write_text("Cloudflare Pages change\n")
            run("git", "add", ".", cwd=root)
            run(*commit, "update both Pages sites", cwd=root)
            sites_revision = run("git", "rev-parse", "HEAD", cwd=root).stdout.strip()
            for test in (
                "backend/tests/test_runtime.py",
                "frontend/src/Tests/Runtime.test.tsx",
                "frontend/e2e/runtime.spec.ts",
            ):
                (root / test).parent.mkdir(parents=True, exist_ok=True)
                (root / test).write_text("A test reaches no running service\n")
            run("git", "add", ".", cwd=root)
            run(*commit, "test change", cwd=root)
            target = run("git", "rev-parse", "HEAD", cwd=root).stdout.strip()
            stack = root / "stack"
            stack.mkdir()
            record = stack / "release.json"
            inventory = root / "inventory.yml"
            inventory.write_text(
                yaml.safe_dump(
                    {
                        "all": {
                            "vars": {
                                "ansible_connection": "local",
                                "ansible_become": False,
                                "ansible_python_interpreter": sys.executable,
                                "stack_dir": str(stack),
                                "deployment_decision_file": str(root / "decision"),
                            },
                            "children": {"swarm_manager": {"hosts": {"manager": {}}}},
                        }
                    }
                )
            )
            for verified, decision in [
                (initial, "yes"),
                (runtime_revision, "no"),
                (sites_revision, "no"),
                (None, "yes"),
            ]:
                with self.subTest(verified=verified):
                    if verified is None:
                        record.unlink()
                    else:
                        record.write_text(
                            json.dumps({"application_revision": verified})
                        )
                    ansible(
                        "playbook",
                        "-i",
                        str(inventory),
                        str(playbook),
                        env=os.environ
                        | {
                            "ANSIBLE_CONFIG": str(ROOT / "ansible/ansible.cfg"),
                            "OFFKEY_RELEASE_REVISION": target,
                        },
                    )
                    self.assertEqual((root / "decision").read_text(), decision)
