"""Agents that sign in with a key in place of a password."""

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    exists,
    func,
    select,
    text,
)
from sqlalchemy.orm import Mapped, column_property, mapped_column

from .base import Base


class HostedAgent(Base):
    """The agent the server runs itself to answer design conversations.

    It has no key anyone holds: the server signs its calls in itself.
    """

    __tablename__ = "hosted_agents"

    agent_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True
    )


class AgentOwner(Base):
    """The member who made an agent key; only they hand it design conversations.

    Removing the member removes the row, so the key then answers no one's.
    """

    __tablename__ = "agent_owners"

    agent_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True
    )
    member_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )


class Agent(Base):
    """An agent and the digest of its key. Deleting the row revokes the key."""

    __tablename__ = "agents"
    __table_args__ = (Index("uq_agents_name_lower", text("lower(name)"), unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    key_hint: Mapped[str] = mapped_column(Text, nullable=False)
    # Every key designs, tests and proposes. What it may start is allowed per
    # key: nothing, services in shadow, or live ones as well (AgentStarts).
    starts: Mapped[str] = mapped_column(
        Text, nullable=False, default="nothing", server_default=text("'nothing'")
    )
    # The member's email, kept as text so it outlives the member.
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    hosted: Mapped[bool] = column_property(exists().where(HostedAgent.agent_id == id))
    created_by_id: Mapped[int | None] = column_property(
        select(AgentOwner.member_id)
        .where(AgentOwner.agent_id == id)
        .correlate_except(AgentOwner)
        .scalar_subquery()
    )
