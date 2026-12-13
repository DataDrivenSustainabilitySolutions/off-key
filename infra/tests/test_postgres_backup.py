"""PostgreSQL backups: WAL archiving, base backups, the off-host copy and alerts."""

import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader
from support import ROOT, load_script

backup = load_script("postgres_backup")


def ansible_bool(value):
    return value if isinstance(value, bool) else str(value).lower() in {"1", "true"}


def overlay(**variables):
    environment = Environment(loader=FileSystemLoader(ROOT / "stack"))
    environment.filters["bool"] = ansible_bool
    template = environment.get_template("docker-compose.persistence.yml.j2")
    return yaml.safe_load(template.render(**variables))


def settings(command):
    return dict(item.split("=", 1) for item in command if "=" in item)


class WalArchiveOverlayTests(unittest.TestCase):
    def test_archiving_mounts_its_own_volume(self):
        model = overlay(persist_postgres=True)
        postgres = model["services"]["postgres"]
        self.assertIn(
            "postgres_wal_archive:/var/lib/postgresql/wal-archive", postgres["volumes"]
        )
        self.assertEqual(
            set(model["volumes"]), {"postgres_data", "postgres_wal_archive"}
        )
        archive = settings(postgres["command"])
        self.assertEqual(archive["archive_mode"], "on")
        self.assertEqual(archive["archive_timeout"], "300")
        # Compose and Swarm each interpolate once; the shell sees "$@" and $f.
        self.assertTrue(
            postgres["entrypoint"][2].endswith('exec docker-entrypoint.sh "$$@"')
        )
        self.assertNotRegex(archive["archive_command"], r"(?<!\$)\$f")

    def test_overlay_command_repeats_every_base_setting(self):
        base = yaml.safe_load((ROOT / "stack/docker-compose.swarm.yml").read_text())
        model = overlay(persist_postgres=True)
        base_command = base["services"]["postgres"]["command"]
        command = model["services"]["postgres"]["command"]
        self.assertEqual(command[0], base_command[0])
        self.assertLessEqual(settings(base_command).items(), settings(command).items())

    def test_archiving_needs_persistent_data(self):
        model = overlay(persist_postgres=False)
        self.assertNotIn("postgres", model.get("services") or {})


class BaseBackupTests(unittest.TestCase):
    def test_wal_segment_names_follow_postgres(self):
        self.assertEqual(backup.wal_segment(1, "0/3000028"), "000000010000000000000003")
        self.assertEqual(
            backup.wal_segment(2, "1A/FF000000"), "000000020000001A000000FF"
        )
        with self.assertRaises(ValueError):
            backup.wal_segment(1, "not-an-lsn")

    def test_oldest_needed_segment_reads_the_manifest_start(self):
        manifest = {"WAL-Ranges": [{"Timeline": 1, "Start-LSN": "0/3000028"}]}
        self.assertEqual(
            backup.oldest_needed_segment(manifest), "000000010000000000000003"
        )
        with self.assertRaises(ValueError):
            backup.oldest_needed_segment({})

    def test_keeps_the_newest_complete_backups_and_ignores_partial_ones(self):
        names = [
            "20261101T033000Z",
            "20261115T033000Z",
            "20261108T033000Z",
            "20261116T120000Z.partial",
        ]
        kept, removable = backup.split_backups(names, 2)
        self.assertEqual(kept, ["20261115T033000Z", "20261108T033000Z"])
        self.assertEqual(removable, ["20261101T033000Z"])

    def test_history_files_older_than_the_oldest_backup_go(self):
        names = [
            "000000010000000000000003.00000028.backup.gz",
            "000000010000000000000003.gz",
            "000000010000000000000007.00000028.backup.gz",
            "000000010000000000000007.gz",
        ]
        self.assertEqual(
            backup.stale_history_files(names, "000000010000000000000007"),
            ["000000010000000000000003.00000028.backup.gz"],
        )

    def test_a_run_backs_up_prunes_and_cleans_the_archive(self):
        manifests = {
            "20261108T033000Z": "0/5000028",
            "20261115T033000Z": "0/7000028",
        }
        state = {
            "base": ["20261101T033000Z", "20261108T033000Z"],
            "wal": [
                "000000010000000000000003.00000028.backup.gz",
                "000000010000000000000005.00000028.backup.gz",
                "000000010000000000000005.gz",
            ],
        }
        calls = []

        def runner(argv):
            calls.append(list(argv))
            if argv[0] == "ls":
                return "\n".join(state[Path(argv[1]).name])
            if argv[0] == "mv":
                state["base"].append(Path(argv[2]).name)
            if argv[0] == "cat":
                start = manifests[Path(argv[1]).parent.name]
                return f'{{"WAL-Ranges": [{{"Timeline": 1, "Start-LSN": "{start}"}}]}}'
            return ""

        result = backup.base_backup(
            runner,
            2,
            archive="/a",
            clock=lambda: datetime(2026, 11, 15, 3, 30, tzinfo=UTC),
        )
        self.assertEqual(result["backup"], "20261115T033000Z")
        self.assertEqual(result["removed"], ["20261101T033000Z"])
        self.assertEqual(result["wal_from"], "000000010000000000000005")
        self.assertIn(["rm", "-r", "--", "/a/base/20261101T033000Z"], calls)
        self.assertIn(
            ["pg_archivecleanup", "-x", ".gz", "/a/wal", "000000010000000000000005"],
            calls,
        )
        self.assertIn(
            ["rm", "--", "/a/wal/000000010000000000000003.00000028.backup.gz"], calls
        )
        self.assertEqual(calls[1][0], "pg_basebackup")
        self.assertIn("--compress=server-gzip", calls[1])

    def test_a_reused_name_never_moves_into_an_existing_backup(self):
        def runner(argv):
            if argv[0] == "ls":
                return "20261115T033000Z"
            raise AssertionError(f"Unexpected {argv}")

        with self.assertRaises(SystemExit):
            backup.base_backup(
                runner,
                2,
                clock=lambda: datetime(2026, 11, 15, 3, 30, tzinfo=UTC),
            )


class OffsiteCopyTests(unittest.TestCase):
    def fake_restic(self, missing=False):
        calls = []

        def restic(stack, image, *args, check=True):
            calls.append(args)
            code = backup.RESTIC_NO_REPOSITORY if missing and args[0] == "cat" else 0
            return type("Done", (), {"returncode": code})()

        return restic, calls

    def test_first_copy_creates_the_repository_and_prunes(self):
        restic, calls = self.fake_restic(missing=True)
        with tempfile.TemporaryDirectory() as state:
            result = backup.offsite_copy(
                "off-key", "restic", 30, restic=restic, state=Path(state)
            )
        self.assertEqual(
            [call[0] for call in calls], ["cat", "init", "backup", "forget"]
        )
        self.assertIn("--keep-within", calls[3])
        self.assertIn("30d", calls[3])
        self.assertEqual(result, {"copied": True, "pruned": True})

    def test_later_copies_prune_once_a_week(self):
        restic, calls = self.fake_restic()
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "off-key-offsite-pruned").touch()
            result = backup.offsite_copy(
                "off-key", "restic", 30, restic=restic, state=Path(state)
            )
        self.assertEqual([call[0] for call in calls], ["cat", "backup"])
        self.assertFalse(result["pruned"])
        self.assertIn("*.partial", calls[1])


class BackupMetricsTests(unittest.TestCase):
    def test_a_failure_keeps_the_last_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = backup.record(
                "off-key", "base", True, directory=Path(directory), now=lambda: 1000.0
            )
            backup.record(
                "off-key", "base", False, directory=Path(directory), now=lambda: 2000.0
            )
            text = path.read_text()
        self.assertIn(
            'aberration_backup_last_attempt_success{stack="off-key",kind="base"} 0',
            text,
        )
        self.assertIn(
            'aberration_backup_last_success_timestamp_seconds{stack="off-key",kind="base"} 1000',
            text,
        )

    def test_a_first_failure_reports_no_success(self):
        text = backup.metrics_text("off-key", "offsite", False, None)
        self.assertNotIn("last_success", text)

    def test_alert_rules_read_only_the_metrics_backups_write(self):
        written = set(
            re.findall(
                r"^(aberration_backup_[a-z_]+)\{",
                backup.metrics_text("s", "base", True, 1.0),
                re.MULTILINE,
            )
        )
        rules = (ROOT / "stack/prometheus-alerts.yml").read_text()
        self.assertEqual(set(re.findall(r"aberration_backup_[a-z_]+", rules)), written)
        for kind in ("base", "offsite"):
            self.assertIn(f'kind="{kind}"', rules)


class BackupRoleTests(unittest.TestCase):
    role = ROOT / "ansible/roles/postgres_backup"

    def unit(self, name, **item):
        environment = Environment(loader=FileSystemLoader(self.role / "templates"))
        defaults = yaml.safe_load((self.role / "defaults/main.yml").read_text())
        return environment.get_template(name).render(
            stack_name="off-key",
            postgres_backup_script=defaults["postgres_backup_script"],
            item=item,
        )

    def test_units_run_only_where_postgres_runs(self):
        service = self.unit(
            "backup.service.j2",
            kind="base",
            description="base backup",
            arguments="--keep 2",
        )
        self.assertIn("label=com.docker.swarm.service.name=off-key_postgres", service)
        self.assertIn(
            "ExecStart=/usr/bin/python3 /usr/local/lib/offkey/postgres_backup.py "
            "base off-key --keep 2",
            service,
        )
        timer = self.unit(
            "backup.timer.j2", description="base backup", schedule="weekly", delay="1m"
        )
        self.assertIn("Persistent=true", timer)

    def test_alert_units_match_the_role(self):
        defaults = yaml.safe_load((self.role / "defaults/main.yml").read_text())
        self.assertEqual(
            defaults["postgres_backup_unit"], "offkey-{{ stack_name }}-postgres"
        )
        rules = (ROOT / "stack/prometheus-alerts.yml").read_text()
        self.assertIn("offkey-{{ $labels.stack }}-postgres-{{ $labels.kind }}", rules)

    def test_deploy_installs_the_role_on_backend_nodes(self):
        plays = yaml.safe_load((ROOT / "ansible/deploy.yml").read_text())
        backups = [play for play in plays if "postgres_backup" in play.get("roles", [])]
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0]["hosts"], "swarm_backend")


if __name__ == "__main__":
    unittest.main()
