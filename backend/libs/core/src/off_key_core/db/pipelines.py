"""Design library and execution history independent of ephemeral service rows."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

# Lifecycle values the database accepts; check constraints enforce them.
RUN_STATUSES = ("reserved", "starting", "running", "stopped", "failed", "cancelled")
ACTIVATION_PHASES = (
    "requested",
    "preflighting",
    "validated",
    "retiring",
    "starting",
    "awaiting_heartbeat",
    "succeeded",
    "cancelling",
    "cancelled",
    "failed",
)


def document():
    return JSON().with_variant(JSONB(), "postgresql")


class MonitoringPipeline(Base):
    __tablename__ = "monitoring_pipelines"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_template: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    draft: Mapped[Any] = mapped_column(document(), nullable=False)
    layout: Mapped[Any] = mapped_column(document(), nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PipelineBlock(Base):
    """A named chain of steps. Designs copy it and keep no reference to it."""

    __tablename__ = "monitoring_pipeline_blocks"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    steps: Mapped[Any] = mapped_column(document(), nullable=False)
    author: Mapped[str | None] = mapped_column(Text, nullable=True)
    author_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    study_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (UniqueConstraint("name", name="uq_pipeline_block_name"),)


PROPOSAL_STATUSES = ("open", "accepted", "declined", "withdrawn")


class PipelineProposal(Base):
    """A design an agent or a member hands to a member to decide on.

    It holds the design itself, so it reads the same after the library or the
    agent's key has changed.
    """

    __tablename__ = "monitoring_pipeline_proposals"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    # The four short fields of MonitorRationale; older proposals have none.
    rationale: Mapped[Any | None] = mapped_column(document(), nullable=True)
    definition: Mapped[Any] = mapped_column(document(), nullable=False)
    layout: Mapped[Any] = mapped_column(document(), nullable=False, default=dict)
    bindings: Mapped[Any] = mapped_column(document(), nullable=False, default=dict)
    # Neither is a foreign key: runs and services are deleted, a proposal stays.
    test_run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    replace_service_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The agent's name or the member's email, kept as text so it outlives both.
    author: Mapped[str] = mapped_column(Text, nullable=False)
    author_kind: Mapped[str] = mapped_column(Text, nullable=False)
    # Tells an agent's own proposals apart; not a foreign key, a key is revoked.
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="open", server_default="open"
    )
    decided_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(
            f"status IN ({', '.join(repr(item) for item in PROPOSAL_STATUSES)})",
            name="ck_pipeline_proposal_status",
        ),
        CheckConstraint(
            "author_kind IN ('agent', 'member')",
            name="ck_pipeline_proposal_author_kind",
        ),
        Index("ix_pipeline_proposals_status_created", "status", "created_at"),
    )


class MonitorEventRecord(Base):
    """Who started or stopped a monitor, and why, one row per step.

    Rows are only added, so a monitor's history shows why it changed. The
    service id is no foreign key: a deleted monitor keeps its history.
    """

    __tablename__ = "monitor_records"
    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), primary_key=True
    )
    service_id: Mapped[str] = mapped_column(Text, nullable=False)
    event: Mapped[str] = mapped_column(Text, nullable=False)
    # The agent's name or the member's email, kept as text so it outlives both.
    author: Mapped[str] = mapped_column(Text, nullable=False)
    author_kind: Mapped[str] = mapped_column(Text, nullable=False)
    # Tells an agent's own monitors apart; not a foreign key, a key is revoked.
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rationale: Mapped[Any | None] = mapped_column(document(), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    shadow: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(
            "event IN ('started', 'stopped')", name="ck_monitor_record_event"
        ),
        CheckConstraint(
            "author_kind IN ('agent', 'member')", name="ck_monitor_record_author_kind"
        ),
        Index("ix_monitor_records_service", "service_id", "id"),
    )


class PipelineRevision(Base):
    __tablename__ = "monitoring_pipeline_revisions"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    pipeline_id: Mapped[str] = mapped_column(
        Text, ForeignKey("monitoring_pipelines.id"), nullable=False, index=True
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    definition: Mapped[Any] = mapped_column(document(), nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    catalog_id: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        UniqueConstraint("pipeline_id", "number", name="uq_pipeline_revision_number"),
    )


class PipelineRun(Base):
    __tablename__ = "monitoring_pipeline_runs"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    # Deliberately no service FK: stop and retention purge delete service rows.
    service_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    revision_id: Mapped[str] = mapped_column(
        Text, ForeignKey("monitoring_pipeline_revisions.id"), nullable=False
    )
    predecessor_run_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("monitoring_pipeline_runs.id"), nullable=True
    )
    execution: Mapped[Any] = mapped_column(document(), nullable=False)
    launch_config: Mapped[Any] = mapped_column(document(), nullable=False)
    layout: Mapped[Any] = mapped_column(document(), nullable=False, default=dict)
    binding_metadata: Mapped[Any | None] = mapped_column(document(), nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="reserved")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The last runtime status when the run ended; the service row that held it
    # is deleted by stop and retention purge.
    final_status: Mapped[Any | None] = mapped_column(document(), nullable=True)
    __table_args__ = (
        CheckConstraint(
            f"status IN ({', '.join(repr(item) for item in RUN_STATUSES)})",
            name="ck_pipeline_run_status",
        ),
    )


class PipelineRunEvent(Base):
    """One lifecycle event of a run, kept after its service row is purged."""

    __tablename__ = "monitoring_pipeline_run_events"
    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), primary_key=True
    )
    run_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("monitoring_pipeline_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[Any] = mapped_column(document(), nullable=False, default=dict)
    __table_args__ = (
        CheckConstraint(
            "source IN ('radar', 'tactic')", name="ck_pipeline_run_event_source"
        ),
        Index(
            "ix_monitoring_pipeline_run_events_run_time", "run_id", "occurred_at", "id"
        ),
    )


class PipelineActivation(Base):
    __tablename__ = "monitoring_pipeline_activations"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    revision_id: Mapped[str] = mapped_column(
        Text, ForeignKey("monitoring_pipeline_revisions.id"), nullable=False
    )
    service_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    run_id: Mapped[str] = mapped_column(
        Text, ForeignKey("monitoring_pipeline_runs.id"), nullable=False
    )
    predecessor_service_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    predecessor_lifecycle_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    retirement_started: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    heartbeat_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    phase: Mapped[str] = mapped_column(
        Text, nullable=False, default="requested", index=True
    )
    claim_reading_ids: Mapped[Any] = mapped_column(document(), nullable=False)
    collection_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    launch_config: Mapped[Any] = mapped_column(document(), nullable=False)
    preflight: Mapped[Any | None] = mapped_column(document(), nullable=True)
    image_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    controller_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Each open phase ends as failed once it outlasts the configured budget.
    phase_entered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(
            f"phase IN ({', '.join(repr(item) for item in ACTIVATION_PHASES)})",
            name="ck_pipeline_activation_phase",
        ),
    )
