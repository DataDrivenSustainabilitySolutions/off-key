"""The tables Dojo and agent tests share, created in one call."""

from off_key_core.db.models import (
    Agent,
    AgentOwner,
    Base,
    DeploymentMaintenance,
    DojoDataset,
    DojoLabel,
    DojoPendingLabel,
    DojoPoint,
    DojoSeries,
    HostedAgent,
    MonitorEventRecord,
    MonitoringPipeline,
    PipelineRevision,
)

# Every table a Dojo workflow reaches. A new Dojo table goes here once, rather
# than into each test module's own list.
DOJO_TABLES = (
    DeploymentMaintenance,
    Agent,
    AgentOwner,
    HostedAgent,
    DojoDataset,
    DojoSeries,
    DojoPoint,
    DojoLabel,
    DojoPendingLabel,
    MonitoringPipeline,
    PipelineRevision,
    MonitorEventRecord,
)


def create_dojo_tables(connection):
    """Create DOJO_TABLES in foreign-key order; for ``connection.run_sync``."""
    Base.metadata.create_all(
        connection, tables=[model.__table__ for model in DOJO_TABLES]
    )
