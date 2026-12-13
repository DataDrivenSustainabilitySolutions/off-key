"""One pool replica's state for Prometheus, read from its bookkeeping on scrape."""

import time
from collections import Counter
from collections.abc import Iterator

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from .worker import RadarPool, resident_bytes


class PoolCollector(Collector):
    """Children, capacity, lease health and child failures of one replica."""

    def __init__(self, pool: RadarPool):
        self.pool = pool

    def collect(self) -> Iterator[Metric]:
        pool = self.pool
        children = list(pool.children.values())
        running = GaugeMetricFamily(
            "aberration_radar_pool_children",
            "Workloads this replica runs, by kind.",
            labels=["kind"],
        )
        by_kind = Counter(child.kind for child in children)
        for kind in pool.options.kinds:
            running.add_metric([kind], by_kind.get(kind, 0))
        yield running
        yield GaugeMetricFamily(
            "aberration_radar_pool_capacity",
            "Workloads this replica may run at once.",
            value=pool.options.capacity,
        )
        yield GaugeMetricFamily(
            "aberration_radar_pool_healthy",
            "1 while the replica's last poll reached the database.",
            value=int(pool.healthy),
        )
        yield GaugeMetricFamily(
            "aberration_radar_pool_lease_age_seconds",
            "Seconds since the replica last renewed its leases.",
            value=time.monotonic() - pool.last_renewed,
        )
        yield GaugeMetricFamily(
            "aberration_radar_pool_children_resident_bytes",
            "Resident memory of every running child.",
            value=sum(
                resident_bytes(child.process.pid) or 0
                for child in children
                if child.process.returncode is None
            ),
        )
        for name, help_text, value in (
            ("crashes", "Children that ended with a crash.", pool.crashes),
            (
                "memory_kills",
                "Children killed for exceeding their memory limit.",
                pool.memory_kills,
            ),
            (
                "lease_losses",
                "Times the replica killed its children because it could not "
                "renew their leases.",
                pool.lease_losses,
            ),
            (
                "gave_up",
                "Workloads left failed after crashing too often.",
                pool.gave_up,
            ),
        ):
            yield CounterMetricFamily(
                f"aberration_radar_pool_{name}", help_text, value=value
            )
