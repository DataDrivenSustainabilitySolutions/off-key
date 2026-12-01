"""Minute and hour rollups of telemetry, so long chart ranges never scan raw rows.

Each rollup row holds one reading's lowest and highest value, sum, count, and
first and last measurement time within its bucket, plus its first, last, lowest
and highest reading as ``[seconds, value]`` or ``[value, seconds]`` pairs for
the raw view. Both are TimescaleDB
continuous aggregates with real-time aggregation, so the newest, not yet
materialized buckets are still answered from the rows below them.
"""

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ..config.logs import logger


@dataclass(frozen=True)
class Rollup:
    view: str
    width_ms: int
    source: str
    definition: str
    # How often the policy runs and how far behind now it stops materializing.
    schedule: str
    end_offset: str


# Seconds since the epoch as an immutable expression, so rematerializing a
# bucket always gives the same result.
SECONDS = (
    "CAST(EXTRACT(EPOCH FROM timestamp - TIMESTAMPTZ '1970-01-01 00:00:00+00') "
    "AS double precision)"
)

MINUTE = Rollup(
    view="telemetry_1m",
    width_ms=60_000,
    source="telemetry",
    definition=f"""
        SELECT charger_id, type,
               time_bucket(INTERVAL '1 minute', timestamp) AS bucket,
               min(value) AS minimum, max(value) AS maximum,
               sum(value) AS total, count(value) AS samples,
               min(timestamp) AS first_at, max(timestamp) AS last_at,
               min(ARRAY[{SECONDS}, value]) AS first_pair,
               max(ARRAY[{SECONDS}, value]) AS last_pair,
               min(ARRAY[value, {SECONDS}]) AS low_pair,
               max(ARRAY[value, -{SECONDS}]) AS high_pair
        FROM telemetry
        WHERE value IS NOT NULL
        GROUP BY charger_id, type, time_bucket(INTERVAL '1 minute', timestamp)
    """,
    schedule="1 minute",
    end_offset="1 minute",
)
HOUR = Rollup(
    view="telemetry_1h",
    width_ms=3_600_000,
    source="telemetry_1m",
    definition="""
        SELECT charger_id, type,
               time_bucket(INTERVAL '1 hour', bucket) AS bucket,
               min(minimum) AS minimum, max(maximum) AS maximum,
               sum(total) AS total, sum(samples) AS samples,
               min(first_at) AS first_at, max(last_at) AS last_at,
               min(first_pair) AS first_pair, max(last_pair) AS last_pair,
               min(low_pair) AS low_pair, max(high_pair) AS high_pair
        FROM telemetry_1m
        GROUP BY charger_id, type, time_bucket(INTERVAL '1 hour', bucket)
    """,
    schedule="1 hour",
    end_offset="1 hour",
)
# Finest first: each rollup is built from the one before it.
ROLLUPS = (MINUTE, HOUR)


def _job(connection: Connection, view: str, proc: str):
    return (
        connection.execute(
            text(
                """
                SELECT job_id, config FROM timescaledb_information.jobs
                WHERE hypertable_schema = 'public' AND hypertable_name = :view
                  AND proc_name = :proc
                """
            ),
            {"view": view, "proc": proc},
        )
        .mappings()
        .one_or_none()
    )


def _reconcile_retention(connection: Connection, view: str, drop_after: str) -> None:
    job = _job(connection, view, "policy_retention")
    if job is not None:
        matches = connection.scalar(
            text(
                "SELECT CAST(CAST(:current AS text) AS interval) "
                "= CAST(CAST(:wanted AS text) AS interval)"
            ),
            {"current": job["config"].get("drop_after"), "wanted": drop_after},
        )
        if matches:
            return
        connection.execute(
            text("SELECT remove_retention_policy(to_regclass(:view))"),
            {"view": f"public.{view}"},
        )
    connection.execute(
        text(
            "SELECT add_retention_policy(to_regclass(:view), "
            "CAST(CAST(:drop_after AS text) AS interval))"
        ),
        {"view": f"public.{view}", "drop_after": drop_after},
    )
    logger.info("Retention policy applied for %s: %s", view, drop_after)


def reconcile_rollups(connection: Connection, drop_after: str) -> None:
    """Create the rollups and their refresh and retention policies once.

    The views start empty; their refresh policies materialize all stored
    history in the background, and real-time aggregation answers from the
    rows below until then. Batches run oldest first: the watermark only moves
    past buckets already materialized, so a partly filled rollup never hides
    older readings.
    """
    for rollup in ROLLUPS:
        connection.execute(
            text(
                f"""
                CREATE MATERIALIZED VIEW IF NOT EXISTS public.{rollup.view}
                WITH (timescaledb.continuous, timescaledb.materialized_only = false)
                AS {rollup.definition}
                WITH NO DATA
                """
            )
        )
        if _job(connection, rollup.view, "policy_refresh_continuous_aggregate") is None:
            connection.execute(
                text(
                    f"""
                    SELECT add_continuous_aggregate_policy(
                        'public.{rollup.view}',
                        start_offset => NULL,
                        end_offset => INTERVAL '{rollup.end_offset}',
                        schedule_interval => INTERVAL '{rollup.schedule}',
                        refresh_newest_first => false
                    )
                    """
                )
            )
        _reconcile_retention(connection, rollup.view, drop_after)
