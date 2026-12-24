"""A version tags exactly the images CI tested for one main commit, once."""

import unittest
from unittest import mock

from support import load_script

versions = load_script("version_release")
REVISION = "a" * 40
OWNER = "ghcr.io/aberrated-systems"
TESTED = {
    "core": f"{OWNER}/off-key-core:sha-aaaaaaa@sha256:{'1' * 64}",
    "frontend": f"{OWNER}/off-key-frontend:sha-aaaaaaa@sha256:{'2' * 64}",
    "mqtt_radar": f"{OWNER}/off-key-mqtt-radar:sha-aaaaaaa@sha256:{'3' * 64}",
    "forecast": f"{OWNER}/off-key-forecast@sha256:{'4' * 64}",
    "postgres": f"timescale/timescaledb:latest-pg15@sha256:{'5' * 64}",
}


class VersionReleaseTests(unittest.TestCase):
    def test_only_the_current_successful_attempt_can_promote_tested_digests(self):
        run = {
            "id": 14,
            "run_attempt": 2,
            "status": "completed",
            "conclusion": "success",
        }
        for head, change, allowed in (
            (REVISION, {}, True),
            ("b" * 40, {}, False),
            (REVISION, {"id": 15}, False),
            (REVISION, {"run_attempt": 3}, False),
            (REVISION, {"conclusion": "failure"}, False),
            (REVISION, {"status": "in_progress"}, False),
        ):
            with (
                self.subTest(head=head, change=change),
                mock.patch.object(versions, "github", return_value={"sha": head}),
                mock.patch.object(
                    versions, "main_runs", return_value={REVISION: run | change}
                ),
                mock.patch.object(
                    versions, "tested_release", return_value={"images": TESTED}
                ),
                mock.patch.object(versions, "tag") as tag,
            ):
                self.assertEqual(versions.promote_latest(REVISION, 14, 2), allowed)
                expected = [
                    mock.call(TESTED[name], "latest")
                    for name in sorted(versions.APPLICATION_IMAGES)
                ]
                self.assertEqual(tag.call_args_list, expected if allowed else [])

    def test_only_plain_semantic_versions_newer_than_every_release_are_accepted(self):
        for bad in ("v1.4.0", "1.4", "1.04.0", "1.4.0-rc1", "latest"):
            with self.subTest(version=bad), self.assertRaises(ValueError):
                versions.parse(bad)
        released = {(1, 4, 0), (0, 9, 3)}
        versions.require_newer("1.4.1", released)
        versions.require_newer("2.0.0", released)
        versions.require_newer("0.1.0", set())
        for old in ("1.4.0", "1.3.9", "0.10.0"):
            with self.subTest(version=old), self.assertRaises(ValueError):
                versions.require_newer(old, released)

    def test_a_version_tag_replaces_the_commit_tag_and_keeps_the_repository(self):
        self.assertEqual(
            versions.versioned(TESTED["core"], "1.4.0"), f"{OWNER}/off-key-core:1.4.0"
        )
        self.assertEqual(
            versions.versioned(TESTED["forecast"], "1.4.0"),
            f"{OWNER}/off-key-forecast:1.4.0",
        )
        self.assertEqual(
            versions.versioned(f"registry:5000/radar@sha256:{'6' * 64}", "1.4.0"),
            "registry:5000/radar:1.4.0",
        )

    def test_release_tags_the_tested_application_digests_then_publishes(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return mock.Mock(stdout='{"html_url": "https://example/releases/v1.4.0"}')

        with (
            mock.patch.object(versions, "github", return_value=[]),
            mock.patch.object(versions, "select_revision", return_value=REVISION),
            mock.patch.object(
                versions, "tested_release", return_value={"images": TESTED}
            ),
            mock.patch.object(versions.subprocess, "run", side_effect=run),
        ):
            url = versions.release("1.4.0", REVISION)

        self.assertEqual(url, "https://example/releases/v1.4.0")
        docker = [command for command in calls if command[0] == "docker"]
        # A new index would leave the tested manifest to retention.
        self.assertTrue(all("--prefer-index=false" in command for command in docker))
        tagged = [command[-2:] for command in docker]
        self.assertEqual(
            sorted(tagged),
            sorted(
                [versions.versioned(TESTED[name], "1.4.0"), TESTED[name]]
                for name in ("core", "frontend", "mqtt_radar", "forecast")
            ),
        )
        publish = calls[-1]
        self.assertEqual(publish[:4], ["gh", "api", "-X", "POST"])
        self.assertIn("tag_name=v1.4.0", publish)
        self.assertIn(f"target_commitish={REVISION}", publish)
        body = next(arg for arg in publish if arg.startswith("body="))
        self.assertIn("ABERRATION_TAG=1.4.0", body)
        self.assertIn(f"sha256:{'3' * 64}", body)
        self.assertNotIn("timescaledb", body)

    def test_an_invalid_or_old_version_tags_nothing(self):
        with (
            mock.patch.object(
                versions, "github", side_effect=[[{"name": "v1.4.0"}], []]
            ),
            mock.patch.object(versions.subprocess, "run") as run,
        ):
            for version in ("1.4", "1.4.0"):
                with self.subTest(version=version), self.assertRaises(ValueError):
                    versions.release(version, REVISION)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
