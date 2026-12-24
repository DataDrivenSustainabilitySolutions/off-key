# RADAR capacity

How the `mqtt-radar` worker pool sizes memory, database connections and monitor leases across replicas.

## Pool architecture and default budgets

Monitors run as supervised child processes inside the `mqtt-radar` worker pool rather than as standalone Docker containers. `core` writes each monitor (and preflight check) as a row in `radar_workloads` pinned to `TACTIC_RADAR_IMAGE`; pool replicas whose `RADAR_POOL_RUNTIME` matches that pin lease rows up to `RADAR_POOL_CAPACITY`:

| Setting | Default | Role |
| --- | --- | --- |
| `RADAR_POOL_REPLICAS` | `1` locally, `2` in production | Number of `mqtt-radar` containers (`replicas × capacity` bounds concurrent running monitors). |
| `RADAR_POOL_CAPACITY` | `8` (`6` on appliance) | Maximum concurrent child processes per replica (`1–256`). |
| `TACTIC_RADAR_MAX_ACTIVE_MONITORS` | `20` (`6` on appliance) | Fleet-wide cap on active + pending monitors enforced under the sensor-claim lock. |
| `TACTIC_POOL_MEMORY_LIMIT` | `512 MiB` (`384 MiB` on appliance) | Hard resident-set (RSS) ceiling across a child's process tree (`python` + `aberration-host`), enforced by the pool with `SIGKILL` (`exit 137`). |
| `TACTIC_RADAR_DEFAULT_MEMORY_LIMIT_MB` | `384 MiB` (`320 MiB` on appliance) | Soft internal RSS cleanup/health threshold inside the child (must sit below `TACTIC_POOL_MEMORY_LIMIT`). |
| WebAssembly instance cap | `16 MiB` | Hard linear-memory ceiling enforced by Wasmtime per component instance inside `aberration-host`. |
| `RADAR_POOL_MEMORY_LIMIT` | `4 GiB` | Container memory limit in Swarm. Size to at least `RADAR_POOL_CAPACITY × TACTIC_POOL_MEMORY_LIMIT` plus ~256 MiB pool overhead so the Linux OOM killer never kills the entire replica before per-child enforcement acts. |
| `TACTIC_RADAR_DEFAULT_MAX_QUEUE_SIZE` | `256` | Maximum scored results buffered in child memory awaiting database persistence. |
| Telemetry read batch | `500` rows | Maximum `telemetry` rows fetched per `log_seq` poll; lagging monitors catch up from TimescaleDB rather than buffering unbounded input in RAM. |
| PostgreSQL connections per monitor | `2` (no overflow) | Dedicated SQLAlchemy pool per child (one connection for evidence/checkpoint writes, a second so health heartbeats can still report when a write blocks). |

### Sizing PostgreSQL connections and memory

Twenty active monitors open up to **40 PostgreSQL connections**, before counting `core`, the `mqtt-radar` pool supervisors themselves, backups and migrations (`max_connections=100` in Swarm and appliance defaults). Always verify `max_connections` headroom, per-child RSS (`TACTIC_POOL_MEMORY_LIMIT`) and container memory (`RADAR_POOL_MEMORY_LIMIT`) together before raising `TACTIC_RADAR_MAX_ACTIVE_MONITORS`.

When a child exceeds `TACTIC_POOL_MEMORY_LIMIT` or exits unexpectedly, the pool records the exit code (for example `137` with a memory-limit hint) and restarts it with exponential backoff up to `RADAR_POOL_MAX_RESTARTS` within the restart window before marking the workload `failed` (`"Crashed N times; not restarted"`).

## Leases, fencing and failover

- **Lease renewal and self-fencing watchdog:** replicas claim `pending` or lease-expired rows via `FOR UPDATE SKIP LOCKED` and renew leases on every poll (`RADAR_POOL_LEASE_SECONDS`, default `30 s`). Individual database statements time out at one-quarter of the lease, and an independent background watchdog kills all local child processes with `SIGKILL` if leases go unrenewed for half the lease duration (`15 s`), ensuring two replicas never run the same monitor concurrently.
- **Graceful handoff:** when a replica stops cleanly (`stop_grace_period: 60s`), it checkpoints and terminates its children and releases their leases immediately so surviving replicas pick them up without waiting for lease expiry.
- **Stop confirmation:** stopping or deleting a monitor sets `desired = stop` on `radar_workloads`. Exclusive reading claims on live monitors remain held—and the row stays leased—until the pool confirms child process exit, after which `core` releases the claims and removes the row.
- **Release preflight replica:** during a Swarm release, before retiring old workers, the playbook starts a temporary preflight-only replica of the target image (`RADAR_POOL_KINDS=preflight`) to verify active monitor launches against the new runtime and removes it afterward.
