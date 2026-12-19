"""The living library: components members and agents write, every version kept.

A version's id is the digest of its name and source, and the source holds its
card, so a version is never edited in place: a change is a new row whose
`parent_id` names the version before. A version moves through four stages:
`draft` (just written), `tested` (a replay on recorded readings passed),
`reviewed` (approved under the promotion policy) and `live` (a running monitor
uses it). Every move is a row in `component_promotions`.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base
from .dojo import document

STAGES = ("draft", "tested", "reviewed", "live")
TARGETS = ("shadow", "live")
LEVELS = ("ask", "reviewer", "automatic")


def _among(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class LibraryComponent(Base):
    __tablename__ = "library_components"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("library_components.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    # Who wrote it: an agent key or a member. The name outlives either.
    agent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    member_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # 'agent' or 'member', kept when the key or the member is gone.
    written_by: Mapped[str] = mapped_column(Text, nullable=False)
    author_name: Mapped[str] = mapped_column(Text, nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("design_conversations.id", ondelete="SET NULL"), nullable=True
    )
    stage: Mapped[str] = mapped_column(Text, nullable=False, default="draft")
    # 'unbuilt', 'built' or 'failed'; the card and the WebAssembly once built.
    build_state: Mapped[str] = mapped_column(Text, nullable=False, default="unbuilt")
    build_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    build_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    card: Mapped[Any | None] = mapped_column(document(), nullable=True)
    role: Mapped[str | None] = mapped_column(Text, nullable=True)
    wasm: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    wasm_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(_among("stage", STAGES), name="ck_library_component_stage"),
        CheckConstraint(
            _among("build_state", ("unbuilt", "built", "failed")),
            name="ck_library_component_build",
        ),
        CheckConstraint(
            _among("written_by", ("agent", "member")),
            name="ck_library_component_author",
        ),
        UniqueConstraint("name", "version", name="uq_library_component_version"),
        Index("ix_library_components_created", "created_at"),
    )


class ComponentReplay(Base):
    """One replay of a built version on recorded readings, as its evidence."""

    __tablename__ = "component_replays"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    component_id: Mapped[str] = mapped_column(
        Text, ForeignKey("library_components.id", ondelete="CASCADE"), nullable=False
    )
    # Input port name to reading id.
    bindings: Mapped[Any] = mapped_column(document(), nullable=False)
    settings: Mapped[Any] = mapped_column(document(), nullable=False)
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ticks: Mapped[int] = mapped_column(Integer, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failure: Mapped[Any | None] = mapped_column(document(), nullable=True)
    # Where it fired, its outputs and its fuel per tick, cut to what a chart shows.
    summary: Mapped[Any] = mapped_column(document(), nullable=False)
    seconds: Mapped[float] = mapped_column(Float, nullable=False)
    requested_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        Index("ix_component_replays_component", "component_id", "created_at"),
    )


class ComponentPromotion(Base):
    """A move of a version to a later stage: asked for, and how it was decided."""

    __tablename__ = "component_promotions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    component_id: Mapped[str] = mapped_column(
        Text, ForeignKey("library_components.id", ondelete="CASCADE"), nullable=False
    )
    from_stage: Mapped[str] = mapped_column(Text, nullable=False)
    to_stage: Mapped[str] = mapped_column(Text, nullable=False)
    # Where it may run once reviewed; none for a move to tested.
    target: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 'replay' for the move to tested, else the policy level that decided it.
    level: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    requested_by: Mapped[str] = mapped_column(Text, nullable=False)
    decided_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    replay_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("component_replays.id", ondelete="SET NULL"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    __table_args__ = (
        CheckConstraint(
            _among("level", ("replay", *LEVELS)), name="ck_component_promotion_level"
        ),
        CheckConstraint(
            _among("state", ("waiting", "approved", "declined")),
            name="ck_component_promotion_state",
        ),
        CheckConstraint(
            f"target IS NULL OR {_among('target', TARGETS)}",
            name="ck_component_promotion_target",
        ),
        Index("ix_component_promotions_component", "component_id", "id"),
        # One move to tested, and one open or approved review per target.
        Index(
            "uq_component_promotion_tested",
            "component_id",
            unique=True,
            postgresql_where=text("to_stage = 'tested'"),
        ),
        Index(
            "uq_component_promotion_review",
            "component_id",
            "target",
            unique=True,
            postgresql_where=text("to_stage = 'reviewed' AND state <> 'declined'"),
        ),
    )


class ComponentPolicyRule(Base):
    """Who promotes a component to review for one target.

    A rule names a target and, optionally, a role and an agent key. The most
    specific rule that matches decides; with none, a member is asked.
    """

    __tablename__ = "component_policy_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="CASCADE"), nullable=True
    )
    level: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(_among("target", TARGETS), name="ck_component_policy_target"),
        CheckConstraint(_among("level", LEVELS), name="ck_component_policy_level"),
        Index(
            "uq_component_policy_rule",
            "target",
            text("coalesce(role, '')"),
            text("coalesce(agent_id, 0)"),
            unique=True,
        ),
    )
