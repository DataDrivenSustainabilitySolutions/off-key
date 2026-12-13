"""Back up persistent PostgreSQL: weekly base backups and an off-host copy.

Runs on the node that holds the postgres task, from the systemd timers the
postgres_backup role installs. PostgreSQL archives every WAL segment,
gzip-compressed, into the archive volume at /var/lib/postgresql/wal-archive.

``base`` takes a base backup into the archive, inside the running container:

1. ``pg_basebackup`` writes ``base/<UTC timestamp>.partial`` (server-side gzip,
   with the WAL it needs) and renames it when complete.
2. Only the newest ``--keep`` complete base backups stay.
3. ``pg_archivecleanup`` removes archived WAL older than the oldest backup kept,
   so every kept backup can still be rolled forward to now.

``offsite`` copies the archive volume (base backups and WAL) to a restic
repository off this node, encrypted, and prunes its snapshots once a week.

Each run records its outcome for the node exporter's textfile collector, which
the BackupFailed, BaseBackupStale and OffsiteCopyStale alerts read.

Usage:
    python3 postgres_backup.py base <stack> [--keep N]
    python3 postgres_backup.py offsite <stack> --image <restic image> [--keep-days N]
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

ARCHIVE = "/var/lib/postgresql/wal-archive"
BACKUP_NAME = re.compile(r"^\d{8}T\d{6}Z$")
HISTORY_FILE = re.compile(r"^([0-9A-F]{24})\.[0-9A-F]{8}\.backup\.gz$")
LSN = re.compile(r"^([0-9A-Fa-f]{1,8})/([0-9A-Fa-f]{1,8})$")
SEGMENT_BYTES = 16 * 1024 * 1024
METRICS_DIR = Path("/var/lib/offkey-node-metrics")
CONFIG_DIR = Path("/etc/offkey")
STATE_DIR = Path("/var/lib/offkey")
CACHE_DIR = Path("/var/cache/offkey-restic")
# restic's exit code when the repository does not exist yet.
RESTIC_NO_REPOSITORY = 10
PRUNE_EVERY_SECONDS = 7 * 86400

Runner = Callable[[Sequence[str]], str]


def wal_segment(timeline: int, lsn: str, segment_bytes: int = SEGMENT_BYTES) -> str:
    """The WAL file that holds ``lsn``, as PostgreSQL names it."""
    match = LSN.match(lsn)
    if match is None:
        raise ValueError(f"Not an LSN: {lsn}")
    position = (int(match[1], 16) << 32) | int(match[2], 16)
    segment = position // segment_bytes
    per_id = 0x100000000 // segment_bytes
    return f"{timeline:08X}{segment // per_id:08X}{segment % per_id:08X}"


def oldest_needed_segment(manifest: dict) -> str:
    """First WAL file the backup described by ``manifest`` needs to recover."""
    ranges = manifest.get("WAL-Ranges") or []
    if not ranges:
        raise ValueError("The backup manifest names no WAL range")
    first = min(ranges, key=lambda item: int(item["Timeline"]))
    return wal_segment(int(first["Timeline"]), first["Start-LSN"])


def stale_history_files(names: list[str], oldest: str) -> list[str]:
    """Backup history files older than ``oldest``; pg_archivecleanup leaves them."""
    return sorted(
        name
        for name in names
        if (match := HISTORY_FILE.match(name)) is not None and match[1] < oldest
    )


def split_backups(names: list[str], keep: int) -> tuple[list[str], list[str]]:
    """(kept, removable) complete backups, newest first; partial ones are left."""
    complete = sorted((n for n in names if BACKUP_NAME.match(n)), reverse=True)
    return complete[:keep], complete[keep:]


def metrics_text(stack: str, kind: str, succeeded: bool, last_success: float | None):
    labels = f'stack="{stack}",kind="{kind}"'
    lines = [
        "# HELP aberration_backup_last_attempt_success 1 if the last run succeeded.",
        "# TYPE aberration_backup_last_attempt_success gauge",
        f"aberration_backup_last_attempt_success{{{labels}}} {int(succeeded)}",
    ]
    if last_success is not None:
        name = "aberration_backup_last_success_timestamp_seconds"
        lines += [
            f"# HELP {name} Time of the last successful run.",
            f"# TYPE {name} gauge",
            f"{name}{{{labels}}} {last_success:.0f}",
        ]
    return "\n".join(lines) + "\n"


def previous_success(path: Path) -> float | None:
    if not path.exists():
        return None
    found = re.search(
        r"^aberration_backup_last_success_timestamp_seconds\{.*\} (\S+)$",
        path.read_text(),
        re.MULTILINE,
    )
    return float(found[1]) if found else None


def record(
    stack: str,
    kind: str,
    succeeded: bool,
    *,
    directory: Path = METRICS_DIR,
    now: Callable[[], float] = time.time,
) -> Path:
    """Write the run's outcome where the node exporter reads it, atomically."""
    path = directory / f"{stack}-postgres-{kind}.prom"
    last = now() if succeeded else previous_success(path)
    temporary = path.with_suffix(".prom.tmp")
    temporary.write_text(metrics_text(stack, kind, succeeded, last))
    os.replace(temporary, path)
    return path


def run(argv: Sequence[str], **options) -> str:
    return subprocess.run(
        list(argv), check=True, capture_output=True, text=True, **options
    ).stdout


def container(stack: str) -> str:
    found = run(
        [
            "docker",
            "ps",
            "-q",
            "--filter",
            f"label=com.docker.swarm.service.name={stack}_postgres",
        ]
    ).split()
    if len(found) != 1:
        raise SystemExit(
            f"Expected one running {stack}_postgres container, found {len(found)}"
        )
    return found[0]


def in_postgres(stack: str) -> Runner:
    name = container(stack)
    return lambda argv: run(["docker", "exec", "-u", "postgres", name, *argv])


def base_backup(
    runner: Runner,
    keep: int,
    *,
    archive: str = ARCHIVE,
    connection: Sequence[str] = ("-U", "postgres"),
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict:
    if keep < 1:
        raise SystemExit("Keep at least one base backup")
    stamp = clock().strftime("%Y%m%dT%H%M%SZ")
    if stamp in runner(["ls", f"{archive}/base"]).split():
        raise SystemExit(f"A base backup named {stamp} already exists")
    partial = f"{archive}/base/{stamp}.partial"
    runner(
        [
            "pg_basebackup",
            *connection,
            "-D",
            partial,
            "-Ft",
            "-X",
            "fetch",
            "--checkpoint=fast",
            "--compress=server-gzip",
        ]
    )
    runner(["mv", partial, f"{archive}/base/{stamp}"])
    kept, removable = split_backups(runner(["ls", f"{archive}/base"]).split(), keep)
    for old in removable:
        runner(["rm", "-r", "--", f"{archive}/base/{old}"])
    manifest = json.loads(runner(["cat", f"{archive}/base/{kept[-1]}/backup_manifest"]))
    oldest = oldest_needed_segment(manifest)
    runner(["pg_archivecleanup", "-x", ".gz", f"{archive}/wal", oldest])
    for name in stale_history_files(runner(["ls", f"{archive}/wal"]).split(), oldest):
        runner(["rm", "--", f"{archive}/wal/{name}"])
    return {"backup": stamp, "kept": kept, "removed": removable, "wal_from": oldest}


def restic(
    stack: str, image: str, *args: str, check: bool = True
) -> subprocess.CompletedProcess:
    config = CONFIG_DIR / f"{stack}-offsite"
    cache = CACHE_DIR / stack
    cache.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{stack}_postgres_wal_archive:/archive:ro",
            "-v",
            f"{config}:/config:ro",
            "-v",
            f"{cache}:/cache",
            "-e",
            "RESTIC_REPOSITORY_FILE=/config/repository",
            "-e",
            "RESTIC_PASSWORD_FILE=/config/password",
            "-e",
            "RESTIC_CACHE_DIR=/cache",
            "--env-file",
            str(config / "environment"),
            image,
            *args,
        ],
        check=check,
        capture_output=True,
        text=True,
    )


def offsite_copy(
    stack: str,
    image: str,
    keep_days: int,
    *,
    restic=restic,
    state: Path = STATE_DIR,
    now: Callable[[], float] = time.time,
) -> dict:
    if restic(stack, image, "cat", "config", check=False).returncode == (
        RESTIC_NO_REPOSITORY
    ):
        restic(stack, image, "init")
    restic(
        stack,
        image,
        "backup",
        "--host",
        stack,
        "--tag",
        "wal-archive",
        "--exclude",
        "*.partial",
        "--exclude",
        "*.part",
        "/archive",
    )
    marker = state / f"{stack}-offsite-pruned"
    pruned = False
    if not marker.exists() or now() - marker.stat().st_mtime > PRUNE_EVERY_SECONDS:
        restic(
            stack,
            image,
            "forget",
            "--host",
            stack,
            "--keep-within",
            f"{keep_days}d",
            "--prune",
        )
        state.mkdir(parents=True, exist_ok=True)
        marker.touch()
        pruned = True
    return {"copied": True, "pruned": pruned}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="kind", required=True)
    base = commands.add_parser("base")
    base.add_argument("stack")
    base.add_argument("--keep", type=int, default=2)
    offsite = commands.add_parser("offsite")
    offsite.add_argument("stack")
    offsite.add_argument("--image", required=True)
    offsite.add_argument("--keep-days", type=int, default=30)
    arguments = parser.parse_args(argv)
    try:
        if arguments.kind == "base":
            result = base_backup(in_postgres(arguments.stack), arguments.keep)
        else:
            result = offsite_copy(arguments.stack, arguments.image, arguments.keep_days)
    except (subprocess.CalledProcessError, ValueError, SystemExit) as error:
        record(arguments.stack, arguments.kind, False)
        detail = getattr(error, "stderr", None) or str(error)
        print(f"{arguments.kind} backup failed: {detail}", file=sys.stderr)
        return 1
    record(arguments.stack, arguments.kind, True)
    json.dump(result, sys.stdout)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
