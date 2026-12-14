"""Dojo datasets: frozen copies of time series, independent of live telemetry.

A dataset never points into ``telemetry``. Retention, catalogue edits and
recording changes therefore leave it untouched, so a comparison run on it can
be repeated later with the same numbers.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


def document():
    return JSON().with_variant(JSONB(), "postgresql")


class DojoDataset(Base):
    __tablename__ = "dojo_datasets"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 'csv' for an upload, 'history' for a copy of recorded readings,
    # 'benchmark' for a series of a public benchmark collection.
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    # Where the points came from: file name and layout, or readings and window.
    source: Mapped[Any] = mapped_column(document(), nullable=False, default=dict)
    # A removed member's datasets stay with the workspace.
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # A key is no member: a dataset it made keeps the agent's name and id.
    # Not a foreign key, a key is revoked; the id lets that key delete it.
    created_by_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    point_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    start_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    end_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # The client's id for the import that made it, so a retry finds it.
    request_id: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    __table_args__ = (
        CheckConstraint(
            "origin IN ('csv', 'history', 'benchmark')", name="ck_dojo_dataset_origin"
        ),
    )


class DojoSeries(Base):
    """One named column of a dataset, such as one reading or one CSV column."""

    __tablename__ = "dojo_dataset_series"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        Text, ForeignKey("dojo_datasets.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    unit: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The catalogue reading a copied series came from; suggests the live
    # reading when a design moves from the Dojo to Monitoring.
    reading_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    point_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    start_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    end_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    __table_args__ = (
        UniqueConstraint("dataset_id", "name", name="uq_dojo_series_name"),
        UniqueConstraint("dataset_id", "position", name="uq_dojo_series_position"),
    )


class DojoPoint(Base):
    """One value. Deliberately no foreign key to its series: a per-row check
    makes a five-million-value import several times slower. The dataset
    service deletes a dataset's points with it."""

    __tablename__ = "dojo_dataset_points"
    series_id: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    # Committed telemetry log position and server receipt time when copied from
    # recorded history; NULL for CSV/benchmark imports.
    log_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    __table_args__ = (
        # One value per series and instant; also the ordered read path.
        PrimaryKeyConstraint("series_id", "timestamp", name="pk_dojo_point"),
        Index(
            "ix_dojo_points_series_log_seq",
            "series_id",
            "log_seq",
            postgresql_where=text("log_seq IS NOT NULL"),
        ),
    )


class DojoLabel(Base):
    """A time interval on a dataset that marks a known problem.

    Labels of one dataset never overlap, so each alarm belongs to at most one.
    Run metrics read the current labels, so editing a label re-scores every
    finished run on the dataset without replaying it.
    """

    __tablename__ = "dojo_dataset_labels"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        Text, ForeignKey("dojo_datasets.id", ondelete="CASCADE"), nullable=False
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # A label added from a pending label keeps the rule that found it and,
    # when an agent proposed it, the agent's name.
    rule: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    suggested_by_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint("end_at > start_at", name="ck_dojo_label_interval"),
        Index("ix_dojo_labels_dataset", "dataset_id", "start_at"),
    )


class DojoPendingLabel(Base):
    """A label a member or an agent proposed, waiting for a member's review.

    Pending labels score no run. A member adds one as a label, maybe changed
    first, or dismisses it. They may overlap each other, never a label.
    """

    __tablename__ = "dojo_pending_labels"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        Text, ForeignKey("dojo_datasets.id", ondelete="CASCADE"), nullable=False
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # The condition that found it, or how an agent says it chose the interval.
    rule: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Like a dataset, an agent's keeps its name and id, not a foreign key.
    created_by_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint("end_at > start_at", name="ck_dojo_pending_label_interval"),
        Index("ix_dojo_pending_labels_dataset", "dataset_id", "start_at"),
    )


class DojoSuite(Base):
    """A benchmark suite: labelled datasets fixed to test designs on, again
    and again. Its datasets never change, so its studies stay comparable; a
    changed list is a new suite derived from it. A suite a key made counts as
    reviewed once a member says so.
    """

    __tablename__ = "dojo_suites"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    derived_from: Mapped[str | None] = mapped_column(
        Text, ForeignKey("dojo_suites.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Like a dataset, an agent's keeps its name and id, not a foreign key.
    created_by_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DojoSuiteDataset(Base):
    __tablename__ = "dojo_suite_datasets"
    suite_id: Mapped[str] = mapped_column(
        Text, ForeignKey("dojo_suites.id", ondelete="CASCADE"), primary_key=True
    )
    # A dataset in a suite cannot be deleted, so the suite never shrinks.
    dataset_id: Mapped[str] = mapped_column(
        Text, ForeignKey("dojo_datasets.id", ondelete="RESTRICT"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (Index("ix_dojo_suite_datasets_dataset", "dataset_id"),)


class DojoExperiment(Base):
    """Designs replayed over suites with settings varied, one study per cell.

    ``config`` keeps the arms, the grid, the repeat keys, the suites and the
    cells, each naming its study. Deleting the experiment through the service
    deletes its studies and their runs.
    """

    __tablename__ = "dojo_experiments"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    config: Mapped[Any] = mapped_column(document(), nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (Index("ix_dojo_experiments_created", "created_at"),)


class DojoInvestigation(Base):
    """A question answered with evidence and reviewed by a member.

    Its record is its entries, written in order and never changed. The status
    is read from them, so it cannot disagree with the record.
    """

    __tablename__ = "dojo_investigations"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Like a dataset, an agent's keeps its name and id, not a foreign key.
    created_by_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (Index("ix_dojo_investigations_created", "created_at"),)


class DojoInvestigationEntry(Base):
    """One entry of an investigation's record, in the order it was written.

    ``body`` keeps what the entry cites, as the API names it. Entries are only
    ever added; deleting the investigation deletes them.
    """

    __tablename__ = "dojo_investigation_entries"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    investigation_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("dojo_investigations.id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[Any] = mapped_column(document(), nullable=False)
    author: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        UniqueConstraint(
            "investigation_id", "position", name="uq_dojo_investigation_entry"
        ),
    )


class DojoStudy(Base):
    """One design replayed over every dataset of a suite, one run each.

    ``config`` keeps the compiled design, the slot bindings by series name
    and the alignment. The runs name the study; deleting it through the
    service deletes them too.
    """

    __tablename__ = "dojo_studies"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    suite_id: Mapped[str] = mapped_column(
        Text, ForeignKey("dojo_suites.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[Any] = mapped_column(document(), nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Like a run, an agent's study keeps its id, and its name in ``config``.
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The experiment that queued it; its studies take one place in the queue.
    experiment_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("dojo_experiments.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (Index("ix_dojo_studies_suite", "suite_id", "created_at"),)


class DojoRun(Base):
    """One detection design replayed over one dataset by the Dojo worker.

    ``config`` holds everything the worker needs: the compiled design, its
    bindings to synthetic per-series topics and the alignment settings, so a
    later edit to the dataset's names or the design library cannot change it.
    A run that compares calibration methods also names them there, with the
    alarm rate they share; the worker adds which of them failed.
    """

    __tablename__ = "dojo_runs"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        Text, ForeignKey("dojo_datasets.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False, default="")
    study_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("dojo_studies.id", ondelete="SET NULL"), nullable=True
    )
    # queued, running, succeeded, failed or cancelled.
    status: Mapped[str] = mapped_column(Text, nullable=False, default="queued")
    config: Mapped[Any] = mapped_column(document(), nullable=False)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    points_total: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    points_read: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    result_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    alarm_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # Why observations produced no result, by reason, as the live monitor counts.
    stats: Mapped[Any] = mapped_column(document(), nullable=False, default=dict)
    metrics_cache: Mapped[Any] = mapped_column(
        document(), nullable=False, default=dict, server_default=text("'{}'")
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    worker: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # The agent whose key queued the run, so that key can delete it. Its name
    # is kept in ``config``. Not a foreign key, a key is revoked.
    created_by_agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_dojo_run_status",
        ),
        # The worker's claim and the active-run limit read by status.
        Index("ix_dojo_runs_status", "status", "created_at"),
        Index("ix_dojo_runs_dataset", "dataset_id"),
        Index("ix_dojo_runs_study", "study_id"),
    )


class DojoRunResult(Base):
    """One detector result of a run. No foreign key, as for dataset points:
    the run service deletes a run's results with it."""

    __tablename__ = "dojo_run_results"
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    phase: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    alarm: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # One bit per calibration method the run compares, in the order of its
    # ``calibration_comparison``, set where that method would have alarmed.
    # Null where no method was asked or the run was still learning.
    method_alarms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The design's learning policy kept the detectors from learning it.
    withheld: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    __table_args__ = (
        PrimaryKeyConstraint("run_id", "sequence", name="pk_dojo_run_result"),
    )
