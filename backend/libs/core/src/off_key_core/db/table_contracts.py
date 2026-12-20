import hashlib
import json
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import (
    MetaData,
    PrimaryKeyConstraint,
    Table,
    UniqueConstraint,
)
from sqlalchemy.sql import func
from sqlalchemy.types import TIMESTAMP


def readings_key(reading_ids: list[str]) -> str:
    """A fixed-size key for a list of readings; a wide list would not fit an index."""
    return hashlib.sha256(json.dumps(reading_ids).encode()).hexdigest()


def _readings_key(context) -> str:
    return readings_key(context.get_current_parameters()["reading_ids"])


def anomalies_table(metadata: MetaData) -> Table:
    """Alarm rows; RADAR writes them, core and the gateway read them."""
    return Table(
        "anomalies",
        metadata,
        Column("alarm_id", Text, nullable=False, default=lambda: str(uuid4())),
        Column("timestamp", TIMESTAMP(timezone=True), nullable=False),
        # Empty for alarms members raise by hand. Monitor IDs stay in history
        # after the monitor is deleted, so this is not a foreign key.
        Column(
            "service_id", Text, nullable=False, default="", server_default=text("''")
        ),
        # The catalogue readings the alarm is about, in input order.
        Column(
            "reading_ids",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
        ),
        Column("readings_key", Text, nullable=False, default=_readings_key),
        Column("anomaly_type", Text, nullable=False, index=True),
        Column("anomaly_value", Float, nullable=False, index=True),
        Column("value_type", Text, nullable=True),
        PrimaryKeyConstraint("alarm_id", "timestamp", name="pk_anomaly"),
        UniqueConstraint(
            "service_id", "timestamp", "readings_key", name="uq_anomaly_target"
        ),
        Index(
            "idx_anomaly_timestamp_desc",
            "timestamp",
            postgresql_using="btree",
            postgresql_ops={"timestamp": "DESC"},
        ),
        Index("idx_anomaly_reading_ids_gin", "reading_ids", postgresql_using="gin"),
    )


def alarm_notifications_table(metadata: MetaData) -> Table:
    """Alarms the alert recipients have not been told about yet.

    A row is written in the transaction that stores its alarm, and removed once
    the email naming it is sent. ``due_at`` is when the next attempt may run.
    """
    return Table(
        "alarm_notifications",
        metadata,
        Column("alarm_id", Text, primary_key=True),
        Column("timestamp", TIMESTAMP(timezone=True), nullable=False),
        Column(
            "queued_at",
            TIMESTAMP(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
        Column("attempts", Integer, nullable=False, server_default=text("0")),
        Column(
            "due_at",
            TIMESTAMP(timezone=True),
            nullable=False,
            server_default=func.now(),
        ),
        Index("ix_alarm_notifications_due", "due_at"),
    )


def radar_runtime_checkpoints_table(metadata: MetaData) -> Table:
    """One authenticated, bounded recovery snapshot per managed monitor."""
    return Table(
        "radar_runtime_checkpoints",
        metadata,
        Column(
            "service_id",
            Text,
            ForeignKey(
                "services.id", ondelete="CASCADE", name="fk_radar_checkpoint_service"
            ),
            primary_key=True,
        ),
        Column("format_version", Integer, nullable=False),
        Column("configuration_fingerprint", Text, nullable=False),
        Column("runtime_fingerprint", Text, nullable=False),
        Column("processed_count", BigInteger, nullable=False),
        Column("saved_at", TIMESTAMP(timezone=True), nullable=False),
        Column("payload", LargeBinary, nullable=False),
        Column("signature", Text, nullable=False),
        CheckConstraint("processed_count >= 0", name="ck_radar_checkpoint_count"),
    )


def monitoring_evidence_table(metadata: MetaData) -> Table:
    return Table(
        "monitoring_evidence",
        metadata,
        Column("service_id", Text, nullable=False),
        Column("timestamp", TIMESTAMP(timezone=True), nullable=False),
        Column("sequence_number", Integer, nullable=False),
        Column(
            "reading_ids",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
        ),
        Column(
            "input_timestamps",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
        ),
        Column(
            "strategy",
            Text,
            nullable=False,
            default="static_baseline",
            server_default=text("'static_baseline'"),
        ),
        Column("model_type", Text, nullable=True),
        Column("p_value", Float, nullable=True),
        Column("anomaly_score", Float, nullable=True),
        Column("e_value", Float, nullable=True),
        Column("e_value_is_infinite", Boolean, nullable=False, default=False),
        Column("log_e_value", Float, nullable=True),
        Column("restarted_martingale", Float, nullable=True),
        Column(
            "restarted_martingale_is_infinite",
            Boolean,
            nullable=False,
            default=False,
        ),
        Column("log_restarted_martingale", Float, nullable=True),
        Column(
            "tracker_results",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            default=list,
            server_default=text("'[]'"),
        ),
        # Each detector's score and surprise when the policy combines several.
        Column(
            "detector_results",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            default=list,
            server_default=text("'[]'"),
        ),
        # The features each detector scored, after every step before it.
        Column(
            "detector_inputs",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            default=list,
            server_default=text("'[]'"),
        ),
        # What each forecaster step expected of the observation, with its band.
        Column(
            "forecasts",
            JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            default=list,
            server_default=text("'[]'"),
        ),
        Column("threshold", Float, nullable=False),
        Column("alarm", Boolean, nullable=False, default=False),
        # The policy fired and a Mute alarms step kept the alarm from being raised.
        Column(
            "muted",
            Boolean,
            nullable=False,
            default=False,
            server_default=text("false"),
        ),
        Column(
            "created",
            DateTime(timezone=True),
            server_default=func.now(),
            index=True,
        ),
        PrimaryKeyConstraint(
            "service_id",
            "timestamp",
            "sequence_number",
            name="pk_monitoring_evidence",
        ),
        CheckConstraint(
            "(strategy = 'static_baseline' AND p_value IS NOT NULL) OR "
            "(strategy IN ('adaptive_stream', 'component_graph') "
            "AND anomaly_score IS NOT NULL "
            "AND anomaly_score <> 'NaN'::double precision "
            "AND anomaly_score NOT IN "
            "('Infinity'::double precision, '-Infinity'::double precision))",
            name="ck_monitoring_evidence_strategy_payload",
        ),
        Index(
            "idx_monitoring_evidence_created_cursor",
            "created",
            "timestamp",
            "service_id",
            "sequence_number",
        ),
        Index(
            "idx_monitoring_evidence_service_sequence",
            "service_id",
            "sequence_number",
        ),
        Index(
            "idx_monitoring_evidence_reading_ids_gin",
            "reading_ids",
            postgresql_using="gin",
        ),
    )
