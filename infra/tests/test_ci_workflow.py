"""CI is one workflow whose single, stable gate job stands for every check."""

import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from support import ROOT, run

WORKFLOWS = ROOT.parent / ".github/workflows"
GATE = "ci-gate"


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def load_plan():
    spec = importlib.util.spec_from_file_location(
        "ci_plan", ROOT.parent / ".github/scripts/ci_plan.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Stand-ins for the runner's docker and python3: record every pull, resolve image
# names locally and hand anything else to the real interpreter.
DOCKER_STUB = """#!/bin/sh
echo "$*" >> "$DOCKER_LOG"
"""
PYTHON_STUB = f"""#!/bin/sh
if [ "$1" = .github/scripts/release_image.py ]; then
  echo "ghcr.io/example/$2:release"
elif [ "$1" = infra/scripts/pin_release.py ] && [ "$2" = "$GITHUB_SHA" ] && [ "$3" = --published-image ] && [ "$4" = mqtt_radar ]; then
  echo "ghcr.io/example/mqtt_radar@sha256:pinned"
else
  exec {sys.executable} "$@"
fi
"""


def needs(job):
    value = job.get("needs", [])
    return [value] if isinstance(value, str) else value


class CiWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.jobs = workflow("ci.yml")["jobs"]

    def test_triage_only_writes_metadata_for_trusted_pull_requests(self):
        triage = workflow("pr-triage.yml")
        self.assertEqual(list(triage["on"]), ["pull_request"])
        job = triage["jobs"]["triage"]
        self.assertIn(
            "github.event.pull_request.head.repo.full_name == github.repository",
            job["if"],
        )
        self.assertEqual(job["permissions"], {"pull-requests": "write"})
        self.assertFalse(any("uses" in step for step in job["steps"]))

    def test_publish_only_pushes_candidates_and_passes_the_build_digests(self):
        steps = workflow("docker-images.yml")["jobs"]["build-images"]["steps"]
        self.assertNotIn("latest", str(steps))
        build = next(step for step in steps if step.get("id") == "build")
        self.assertIn(":sha-${{ github.sha }}", build["with"]["tags"])
        self.assertTrue(
            any("steps.build.outputs.digest" in step.get("run", "") for step in steps)
        )
        self.assertTrue(
            any(
                step.get("with", {}).get("name") == "published-${{ matrix.service }}"
                for step in steps
            )
        )
        for job in ("deployment-smoke", "radar"):
            download = next(
                step
                for step in self.jobs[job]["steps"]
                if step.get("with", {}).get("pattern") == "published-*"
            )
            self.assertNotIn("run-id", download["with"])
            self.assertIn("github.event_name == 'push'", download["if"])

    def test_latest_is_promoted_after_eligibility_without_stack_secrets(self):
        job = workflow("deploy-production.yml")["jobs"]["promote"]
        self.assertEqual(job["needs"], "eligibility")
        self.assertIn("github.event_name == 'workflow_run'", job["if"])
        self.assertIn("needs.eligibility.outputs.ready == 'true'", job["if"])
        self.assertEqual(
            job["permissions"],
            {"actions": "read", "contents": "read", "packages": "write"},
        )
        self.assertNotIn("environment", job)
        self.assertEqual(job["concurrency"]["cancel-in-progress"], "false")

    def test_only_completed_or_disabled_stacks_record_automatic_release_decisions(self):
        steps = workflow("deploy-production.yml")["jobs"]["deploy"]["steps"]
        record = next(
            step for step in steps if step.get("name", "").startswith("Record ")
        )
        self.assertIn("steps.release.outputs.disabled", record["if"])
        for stack in ("prod", "demo"):
            self.assertIn(f"steps.{stack}.outputs.outcome", record["if"])
            command = next(step["run"] for step in steps if step.get("id") == stack)
            for result in ("deployed", "unchanged"):
                self.assertIn(f"outcome={result}", command)

    def test_the_gate_needs_every_job_so_none_can_fall_outside_it(self):
        gate = self.jobs[GATE]
        self.assertEqual(sorted(needs(gate)), sorted(set(self.jobs) - {GATE}))
        self.assertEqual(gate["if"], "always()")

    def test_the_required_check_name_is_constant(self):
        # Branch rules match check names literally; a matrix value or expression in
        # the gate's name would silently detach the rule on the next version bump.
        self.assertEqual(self.jobs[GATE]["name"], GATE)
        self.assertNotIn("strategy", self.jobs[GATE])

    def test_the_gate_enforces_the_plan_not_a_blanket_skip(self):
        steps = self.jobs[GATE]["steps"]
        gate = steps[-1]
        self.assertEqual(gate["env"]["NEEDS"], "${{ toJSON(needs) }}")
        self.assertEqual(gate["env"]["PLAN"], "${{ needs.changes.outputs.plan }}")
        self.assertEqual(gate["run"], "python3 .github/scripts/ci_gate.py")
        self.assertNotIn("if", gate)
        self.assertNotIn("continue-on-error", gate)

    def test_every_planned_job_is_selected_by_its_own_plan_entry(self):
        plan = load_plan()
        self.assertEqual(set(plan.JOBS), set(self.jobs) - {GATE, "changes"})
        for name in plan.JOBS:
            with self.subTest(job=name):
                condition = self.jobs[name]["if"]
                self.assertTrue(
                    f"fromJSON(needs.changes.outputs.plan).{name}" in condition
                    or f"fromJSON(needs.changes.outputs.plan)['{name}']" in condition
                )
                self.assertIn("changes", needs(self.jobs[name]))
        self.assertNotIn("if", self.jobs["changes"])
        self.assertEqual(needs(self.jobs["changes"]), [])

    def test_exactly_one_image_job_runs_per_event(self):
        self.assertEqual(
            self.jobs["publish"]["if"],
            "github.event_name == 'push' && fromJSON(needs.changes.outputs.plan).publish",
        )
        self.assertTrue(
            self.jobs["images"]["if"].startswith("github.event_name != 'push' && ")
        )
        self.assertNotIn("with", self.jobs["images"])
        self.assertNotIn("publish", self.jobs["publish"]["with"])

    def test_cheap_checks_gate_the_costly_jobs(self):
        for name in (
            "backend",
            "components",
            "contracts",
            "infrastructure",
            "collection",
            "observability",
            "images",
            "publish",
            "radar",
            "deployment-smoke",
        ):
            with self.subTest(job=name):
                self.assertIn("lint", needs(self.jobs[name]))
        self.assertIn("frontend", needs(self.jobs["deployment-smoke"]))
        # Independent suites do not wait for each other.
        for name in (
            "backend",
            "components",
            "infrastructure",
            "collection",
            "observability",
        ):
            self.assertEqual(needs(self.jobs[name]), ["changes", "lint"])
        self.assertEqual(needs(self.jobs["lint"]), ["changes"])
        self.assertEqual(needs(self.jobs["frontend"]), ["changes"])
        self.assertEqual(needs(self.jobs["frontend-browser"]), ["changes", "frontend"])
        self.assertNotIn("frontend-browser", needs(self.jobs["deployment-smoke"]))

    def test_version_independent_checks_run_once(self):
        lint = [step.get("run", "") for step in self.jobs["lint"]["steps"]]
        backend = [step.get("run", "") for step in self.jobs["backend"]["steps"]]
        for command in (
            "pre-commit run",
            "ty check",
            "generate_pipeline_types.py",
            "test_ci_plan",
            "test_ci_workflow",
            "test_toolchain",
            "test_platform_pins",
        ):
            self.assertTrue(any(command in run for run in lint), command)
            self.assertFalse(any(command in run for run in backend), command)
        # The planner names the interpreters (ci_plan.PYTHONS) for each run.
        self.assertEqual(
            self.jobs["backend"]["strategy"]["matrix"]["python"],
            "${{ fromJSON(needs.changes.outputs['backend-python']) }}",
        )
        self.assertEqual(
            self.jobs["changes"]["outputs"]["backend-python"],
            "${{ steps.plan.outputs.backend-python }}",
        )

    def test_mocked_browser_rejects_a_changed_build_before_extracting_it(self):
        step = next(
            step
            for step in self.jobs["frontend-browser"]["steps"]
            if step.get("name") == "Verify and unpack the checked frontend"
        )
        self.assertEqual(
            step["env"]["EXPECTED_SHA256"], "${{ needs.frontend.outputs.dist-sha256 }}"
        )
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            (directory / "frontend-build").mkdir()
            (directory / "frontend").mkdir()
            archive = directory / "frontend-build/frontend-dist.tar.gz"
            archive.write_bytes(b"changed archive that must never reach tar")
            env = os.environ | {
                "RUNNER_TEMP": str(directory),
                "GITHUB_WORKSPACE": str(directory),
            }
            for expected in ("", "0" * 64):
                with self.subTest(expected=expected):
                    result = run(
                        "bash",
                        "-c",
                        step["run"],
                        env=env | {"EXPECTED_SHA256": expected},
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(list((directory / "frontend").iterdir()))
            # A valid archive of this run's checked dist can be unpacked.
            source = directory / "source/dist"
            source.mkdir(parents=True)
            (source / "index.html").write_text("checked build")
            run("tar", "-C", source.parent, "-czf", archive, "dist")
            run(
                "bash",
                "-c",
                step["run"],
                env=env
                | {
                    "EXPECTED_SHA256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                },
            )
            self.assertEqual(
                (directory / "frontend/dist/index.html").read_text(), "checked build"
            )

    def test_main_rehearses_the_images_this_run_published(self):
        smoke = self.jobs["deployment-smoke"]
        self.assertIn("publish", needs(smoke))
        self.assertIn("images", needs(smoke))
        for job in (smoke, self.jobs["radar"]):
            self.assertIn(
                "github.event_name == 'push' && needs.publish.result == 'success'",
                job["if"],
            )
            self.assertIn(
                "github.event_name != 'push' && needs.images.result == 'success'",
                job["if"],
            )
            self.assertNotIn("actions", job["permissions"])
            self.assertEqual(job["permissions"]["packages"], "read")
        prepare = next(
            step
            for step in smoke["steps"]
            if step["name"] == "Prepare disposable production Swarm"
        )
        self.assertNotIn("uses", prepare)
        self.assertEqual(
            prepare["env"]["OFFKEY_REHEARSAL_IMAGES"],
            "${{ github.event_name != 'push' && 'loaded' || 'published' }}",
        )

    def test_both_swarms_run_disjoint_required_deployment_tests(self):
        smoke = self.jobs["deployment-smoke"]
        strategy = smoke["strategy"]
        self.assertEqual(strategy["fail-fast"], "false")
        self.assertEqual(
            strategy["matrix"]["include"],
            [
                {
                    "lane": "rehearsal",
                    "tests": "deployment and not static_cutover",
                    "evidence": "redeployment-evidence",
                },
                {
                    "lane": "browser",
                    "tests": "deployment and static_cutover",
                    "evidence": "static-cutover-evidence",
                },
            ],
        )
        steps = smoke["steps"]
        (deployment,) = [s for s in steps if "pytest" in s.get("run", "")]
        self.assertNotIn("if", deployment)
        self.assertEqual(deployment["env"]["DEPLOYMENT_TESTS"], "${{ matrix.tests }}")
        self.assertIn('pytest -m "$DEPLOYMENT_TESTS"', deployment["run"])
        self.assertIn("require_executed_tests.py", deployment["run"])
        self.assertIn("--durations=0", deployment["run"])
        reports = next(
            s
            for s in steps
            if s.get("with", {}).get("name") == "${{ matrix.evidence }}"
        )
        self.assertEqual(reports["if"], "always()")
        for path in (
            "deployment-results.xml",
            "static-release-evidence.json",
            "redeploy-evidence.json",
        ):
            self.assertIn(path, reports["with"]["path"])
        evidence = next(
            step
            for step in steps
            if step.get("with", {}).get("name") == "production-release"
        )
        self.assertIn("matrix.lane == 'rehearsal'", evidence["if"])

    def test_cutovers_use_the_verified_stack_before_browser_overrides(self):
        steps = self.jobs["deployment-smoke"]["steps"]
        (auth,) = [s for s in steps if "--project=auth-setup" in s.get("run", "")]
        deployment = next(s for s in steps if "pytest" in s.get("run", ""))
        (browser,) = [s for s in steps if "npm run test:e2e" in s.get("run", "")]
        self.assertNotIn("if", auth)
        self.assertLess(steps.index(auth), steps.index(deployment))
        self.assertLess(steps.index(deployment), steps.index(browser))
        for step in steps[: steps.index(deployment)]:
            if "docker service update" in step.get("run", ""):
                self.assertEqual(step["if"], "matrix.lane == 'rehearsal'")
        self.assertEqual(browser["if"], "matrix.lane == 'browser'")
        self.assertIn("--env PLAYWRIGHT_REUSE_AUTH=1", browser["run"])
        self.assertIn("npm run test:e2e:production\n", browser["run"])

    def test_browser_projects_are_covered_once_without_parallel_shared_mutations(self):
        scripts = json.loads((ROOT.parent / "frontend/package.json").read_text())[
            "scripts"
        ]

        def projects(script):
            return set(re.findall(r"--project=([\w-]+)", scripts[script]))

        mocked = projects("test:e2e:mocked")
        production = projects("test:e2e:production")
        self.assertTrue(mocked)
        self.assertTrue(production)
        self.assertFalse(mocked & production)
        self.assertEqual(mocked | production, projects("test:e2e"))
        commands = "\n".join(
            step.get("run", "") for step in self.jobs["deployment-smoke"]["steps"]
        )
        self.assertIn("npm run test:e2e:production", commands)
        self.assertNotIn("npm run test:e2e:mocked", commands)
        self.assertNotIn("--workers", scripts["test:e2e:production"])

    def test_other_events_reuse_one_verified_image_build(self):
        images = self.jobs["images"]
        self.assertNotIn("permissions", images)
        build = next(step for step in images["steps"] if step.get("id") == "build")
        self.assertIn("build-ci-images", build["with"]["run"])
        action = yaml.safe_load(
            (ROOT.parent / build["uses"] / "action.yml").read_text()
        )
        self.assertEqual(set(action.get("outputs", {})), set(images["outputs"]))
        upload = images["steps"][-1]
        self.assertEqual(upload["with"]["name"], "ci-images")
        self.assertEqual(upload["with"]["retention-days"], "1")
        self.assertTrue(
            any(
                "check_nginx_startup.py" in step.get("run", "")
                for step in images["steps"]
            )
        )
        for name in ("radar", "deployment-smoke"):
            load = next(
                step
                for step in self.jobs[name]["steps"]
                if step.get("uses") == "./.github/actions/load-ci-images"
            )
            self.assertEqual(load["if"], "github.event_name != 'push'")
            self.assertEqual(
                load["with"],
                {
                    "manifest": "${{ needs.images.outputs.manifest }}",
                    "archive-sha256": "${{ needs.images.outputs.archive-sha256 }}",
                },
            )
        # No job other than the images job builds a current application image.
        for name, job in self.jobs.items():
            for step in job.get("steps", []):
                text = step.get("run", "") + step.get("with", {}).get("run", "")
                if name != "images":
                    self.assertNotIn("build-ci-images", text)
                    self.assertNotIn("backend/Dockerfile", text)

    def test_only_main_publish_jobs_can_write_packages(self):
        self.assertEqual(workflow("ci.yml")["permissions"], {"contents": "read"})
        writers = [
            name
            for name, job in self.jobs.items()
            if job.get("permissions", {}).get("packages") == "write"
        ]
        self.assertEqual(set(writers), {"publish"})
        for name in writers:
            self.assertIn("github.event_name == 'push'", self.jobs[name]["if"])
        published = workflow("docker-images.yml")
        self.assertEqual(list(published["on"]), ["workflow_call"])
        self.assertNotIn("publish", published["on"]["workflow_call"]["inputs"])

    def test_static_job_validates_cloudflare_pages_bundles_without_packages_write(self):
        static = self.jobs["static"]
        self.assertNotIn("permissions", static)
        steps = {step.get("name"): step for step in static["steps"]}
        self.assertIn(
            "check_static.py", steps["Check public content and generated assets"]["run"]
        )
        self.assertIn("sites/docs/build.py", steps["Build documentation bundle"]["run"])

    def test_every_pages_trigger_selects_validation_alongside_app_changes(self):
        plan = load_plan()
        for pattern in workflow("deploy-sites.yml")["on"]["push"]["paths"]:
            with self.subTest(pattern=pattern):
                self.assertTrue(plan.touches_pages(pattern.replace("**", "file")))

    def test_published_and_tested_images_share_their_build_inputs(self):
        matrix = workflow("docker-images.yml")["jobs"]["build-images"]["strategy"][
            "matrix"
        ]["include"]
        for entry in matrix:
            with self.subTest(service=entry["service"]):
                if entry["service"] == "frontend":
                    self.assertEqual(entry["target"], "production")
                    continue
                expected_target = {
                    "core": "core",
                    "mqtt-radar": "radar",
                }.get(entry["service"], "")
                expected_contexts = (
                    "components=./components"
                    if entry["service"] in {"core", "mqtt-radar"}
                    else ""
                )
                self.assertEqual(entry["target"], expected_target)
                self.assertEqual(entry["build_contexts"], expected_contexts)
                from rehearsal_releases import PACKAGE_NAMES

                expected_pkg = PACKAGE_NAMES.get(
                    entry["image_name"], entry["image_name"]
                )
                self.assertIn(f"SERVICE_NAME={expected_pkg}", entry["build_args"])
        build = next(
            step
            for step in workflow("docker-images.yml")["jobs"]["build-images"]["steps"]
            if step.get("id") == "build"
        )
        self.assertIn(
            "GIT_COMMIT=${{ steps.source.outputs.revision }}",
            build["with"]["build-args"],
        )
        self.assertIn(
            "org.opencontainers.image.revision=${{ steps.source.outputs.revision }}",
            build["with"]["labels"],
        )

    def test_build_cache_credentials_reach_only_image_builds(self):
        self.assertEqual(
            self.jobs["publish"]["with"]["cache-fallback-scope-prefix"],
            "docker-validate",
        )
        cached = {
            step["name"]
            for job in self.jobs.values()
            for step in job.get("steps", [])
            if step.get("uses") == "./.github/actions/run-with-build-cache"
        }
        self.assertEqual(cached, {"Build every application image once"})

    def test_radar_image_selection_runs_on_push_and_pull_request(self):
        step = next(
            step
            for step in self.jobs["radar"]["steps"]
            if step.get("name")
            == "Select the production database and this run's RADAR image"
        )
        manifest = {
            "images": {"mqtt_radar": {"reference": "off-key/mqtt-radar:ci-loaded"}}
        }
        for event, radar in (
            ("push", "ghcr.io/example/mqtt_radar@sha256:pinned"),
            ("pull_request", "off-key/mqtt-radar:ci-loaded"),
        ):
            with self.subTest(event=event), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                for name, body in (("docker", DOCKER_STUB), ("python3", PYTHON_STUB)):
                    (tmp / name).write_text(body)
                    (tmp / name).chmod(stat.S_IRWXU)
                (tmp / "step.sh").write_text(step["run"])
                # Only what the runner provides; values the step writes to
                # GITHUB_ENV reach later steps, never this one.
                env = {
                    "PATH": f"{tmp}:{os.environ['PATH']}",
                    "GITHUB_ENV": str(tmp / "github_env"),
                    "GITHUB_EVENT_NAME": event,
                    "GITHUB_SHA": "0" * 40,
                    "MANIFEST": json.dumps(manifest),
                    "DOCKER_LOG": str(tmp / "docker.log"),
                }
                run(
                    "bash", "--noprofile", "--norc", "-e", "-o", "pipefail",
                    tmp / "step.sh", cwd=ROOT.parent, env=env,
                )  # fmt: skip
                self.assertEqual(
                    (tmp / "github_env").read_text().splitlines(),
                    [
                        "TEST_RADAR_DATABASE_IMAGE=ghcr.io/example/postgres:release",
                        f"TEST_RADAR_IMAGE={radar}",
                    ],
                )
                pulls = (tmp / "docker.log").read_text().splitlines()
                self.assertIn("pull --quiet ghcr.io/example/postgres:release", pulls)
                self.assertIn("pull --quiet eclipse-mosquitto:2.0", pulls)
                self.assertEqual(
                    f"pull --quiet {radar}" in pulls, event == "push", pulls
                )

    def test_a_manual_run_cannot_cancel_the_releasing_push_run(self):
        group = workflow("ci.yml")["concurrency"]["group"]
        self.assertIn("${{ github.event_name }}", group)


if __name__ == "__main__":
    unittest.main()
