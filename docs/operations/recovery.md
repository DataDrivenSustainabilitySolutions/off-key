# Recovery

Runbooks for interrupted releases, defective verification steps, code rollbacks and PostgreSQL point-in-time or dump restores.

When a release fails mid-flight, `release.json` retains the last verified SHA while `release-pending.json`, `release-maintenance.json` and the database's `deployment_maintenance` singleton record the in-progress operation. Catalogue and monitor configuration writes stay fenced (`HTTP 503`) until the interrupted operation finishes or is explicitly aborted below—never delete state files manually just to force a newer SHA through.

## Retry the interrupted release

1. **Pause automatic CD:** in GitHub's `production` environment, set `AUTO_DEPLOY_ENABLED=false` (or `DEMO_AUTO_DEPLOY_ENABLED=false` for `off-key-demo`; pause both if shared SSH/Tailscale access failed).
2. **Identify the exact interrupted SHA:** SSH to the Swarm manager and inspect `/opt/stacks/off-key` (or `/opt/stacks/off-key-demo`). Compare `revision` in `release-maintenance.json` with `deployment_maintenance` in PostgreSQL, and inspect `release-pending.json`, `recovery-pending.json` and `release-logs/`. (Note that a GitHub alert issue may reflect a *refused* newer candidate or an early OIDC failure rather than the SHA currently holding maintenance.)
3. **Fix the root cause and re-dispatch the same SHA:** retry runs the interrupted commit's own playbook idempotently—already-applied migrations validate by checksum and restarted monitors are not duplicated. Dispatch **that exact 40-character SHA** (keeping the original `bootstrap` flag).
   - If a [database reset](production.md#schema-baseline-and-database-reset) already completed during the first attempt, **leave `RESET_DATABASE` empty on retry** so you do not wipe data written since.
4. **Verify and re-enable CD:** check the web app, **Sources** status and running monitors, confirm `release-maintenance.json` is gone, then set `AUTO_DEPLOY_ENABLED=true`.

!!! warning
    `RESET_DATABASE` erases the database without taking a pre-reset backup. Post-reset release dumps contain only empty/new state; recovering pre-reset data requires an earlier off-server or WAL-archive backup.

Pre-migration release dumps are stored privately on the database node at `/opt/stacks/off-key/.backup/releases/<SHA>/database.dump` (`0600` permissions, never overwritten on retry and never uploaded to GitHub).

## Complete a release whose post-check is defective

Because retrying executes the attempted SHA's own verification script, a bug in that commit's post-deploy check will fail every retry while the maintenance fence blocks deploying a newer fix commit. If Swarm convergence, `/ready`, monitor restarts and public routes are genuinely healthy, close maintenance manually over SSH:

1. Set `AUTO_DEPLOY_ENABLED=false`.
2. On the backend node running the stack's `core` container, check phase status:
   ```sh
   docker exec <core-container> /app/bin/python -m aberration_core.deployment status <SHA>
   ```
   Confirm it reports phase `restarted`.
3. Complete the operation:
   ```sh
   docker exec <core-container> /app/bin/python -m aberration_core.deployment finish <SHA>
   ```
   This re-verifies restarted monitors and lifts the database write fence.
4. On the Swarm manager, archive the maintenance marker by renaming `<stack_dir>/release-maintenance.json` to `release-maintenance.<SHA>.json` (leaving `release.json` at the prior verified SHA so the next deploy computes its full runtime diff).
5. Merge and deploy the fixed SHA, then re-enable `AUTO_DEPLOY_ENABLED=true`.

## Abandon a release whose monitors cannot recover

If a defect in the attempted SHA prevents restarted monitors from becoming healthy—so neither retry nor `finish` can succeed—abort maintenance to unblock rollback:

1. Set `AUTO_DEPLOY_ENABLED=false`.
2. On the node running `core`, execute:
   ```sh
   docker exec <core-container> /app/bin/python -m aberration_core.deployment abort <SHA>
   ```
   Monitors already restarted continue running (`restarted` in the JSON output); monitors stopped before the failure remain stopped (`not_restarted`) and can be restarted after recovery.
3. Rename `<stack_dir>/release-maintenance.json` to `release-maintenance.<SHA>.json` on the manager, dispatch an earlier compatible SHA or a forward fix, and re-enable `AUTO_DEPLOY_ENABLED=true`.

## Roll back a completed release

To roll back application code when no new SQL migrations were applied, manually dispatch an earlier green `main` SHA (whose GHCR digests are still retained) with `bootstrap` unchecked.

There is **no automatic database schema downgrade**: `off_key_schema_migrations` rejects older binaries that do not recognize an applied migration. Rolling back across a schema migration requires stopping writers in a maintenance window, restoring a pre-upgrade database backup (discarding writes committed after that backup), reconciling maintenance markers, and then deploying the older SHA.

## Continuous WAL archiving and point-in-time restore (PITR)

When `persist_postgres: true` is enabled in production, PostgreSQL continuously gzip-archives completed WAL segments to `postgres_wal_archive` (at least every `postgres_wal_archive_timeout_seconds`, default `300` s), supervised by two systemd timers on the node running `postgres`:

- **`offkey-<stack>-postgres-base`:** takes a physical base backup every Sunday at `03:30` UTC (and once on initial install), retaining the newest `postgres_base_backup_keep` (`2`) base backups and pruning older local WAL files.
- **`offkey-<stack>-postgres-offsite`:** replicates the archive every 15 minutes into the encrypted off-host `restic` repository (`postgres_offsite_repository` / `postgres_offsite_password`), pruning snapshots older than `postgres_offsite_keep_days` (`30`) weekly.

Prometheus alerts (`BackupFailed`, `BaseBackupStale`, `OffsiteCopyStale`, `WalArchiveFailing`, `BackupsMissing`) fire on timer failures or stale archives (`journalctl -u offkey-<stack>-postgres-base`). Always store `postgres_offsite_password` in independent recovery storage outside the cluster and GitHub.

### Restore to a UTC timestamp `T`

On the backend node hosting `off-key_postgres`:

1. Pause automatic deployments (`AUTO_DEPLOY_ENABLED=false`) and scale down writers, then PostgreSQL:
   ```sh
   docker service scale off-key_core=0 off-key_mqtt-radar=0
   docker service scale off-key_postgres=0
   # Wait until no postgres container remains running:
   docker ps --filter label=com.docker.swarm.service.name=off-key_postgres -q
   ```
2. Preserve a safety copy of the current data volume:
   ```sh
   docker run --rm -v off-key_postgres_data:/from -v /var/backups/offkey-before-pitr:/to \
     <postgres-image> cp -a /from/. /to/
   ```
3. *(If recovering onto a replacement host after losing the original node)* Hydrate `off-key_postgres_wal_archive` from off-host `restic` using `/etc/offkey/off-key-offsite/`:
   ```sh
   docker run --rm -v off-key_postgres_wal_archive:/archive \
     -v /etc/offkey/off-key-offsite:/config:ro \
     -e RESTIC_REPOSITORY_FILE=/config/repository \
     -e RESTIC_PASSWORD_FILE=/config/password \
     --env-file /etc/offkey/off-key-offsite/environment \
     <restic-image> restore latest --host off-key --target /
   ```
4. List available base backups (`docker run --rm -v off-key_postgres_wal_archive:/a <postgres-image> ls /a/base`), pick the newest one completed **before** `T`, and prepare recovery with `infra/scripts/postgres_pitr_prepare.sh`:
   ```sh
   docker run --rm --entrypoint sh \
     -e BASE=<base-backup-name> -e TARGET='2026-11-16 12:53:56+00' -e CONFIRM=erase-data \
     -v "$PWD/postgres_pitr_prepare.sh:/prepare.sh:ro" \
     -v off-key_postgres_data:/var/lib/postgresql/data \
     -v off-key_postgres_wal_archive:/var/lib/postgresql/wal-archive \
     <postgres-image> /prepare.sh
   ```
5. Start PostgreSQL (`docker service scale off-key_postgres=1`) and follow its logs until `archive recovery complete`. (If logs report `recovery ended before configured recovery target was reached`, pick an earlier `T` within archived WAL coverage.) Verify the restored data, then remove the three recovery lines from `postgresql.auto.conf`.
6. Scale `off-key_core` and `off-key_mqtt-radar` back to their normal replica counts and re-enable `AUTO_DEPLOY_ENABLED=true`.

Note: PITR preserves user sessions as they stood at `T`. If you rolled back across an account revocation or password reset, disable/rotate those sessions under **Settings → Account → Members**.

## Operator dump backup and restore playbooks

From an operator machine with private local inventory, vault and management SSH access:

```sh
make -C infra backup-stack-prod
make -C infra backup-broker-route-prod
make -C infra restore-stack-prod TS=<backup-timestamp> SERVICES=postgres
```

- Backups download into Git-ignored `infra/stack/state/prod/<TS>/` and write `manifest.json` (with SHA-256 checksums for every artifact) last; temporary staging files on the database node are cleaned up automatically. Never restore a folder lacking a verified `manifest.json`.
- Unlike PITR, `restore-stack-prod` **invalidates all active and remembered user sessions** by incrementing every user's session version and clearing `remembered_sessions`, forcing every member to sign in afresh and preventing post-backup revoked tokens from surviving restore.
- If a restore cutover is interrupted (`recovery-pending.json`), retry with **the exact same `TS` and `SERVICES=postgres`** after stopping any unexpected extra writers and ensuring all zero-replica retiring Swarm tasks have terminated.
- Back up the `broker-route` NFS Tailscale state independently (`backup-broker-route-prod`), and fence any former holder before restoring it so two containers never connect with the same Tailscale node identity simultaneously.
