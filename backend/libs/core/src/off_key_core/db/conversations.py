"""Design conversations: a member and an agent working out a monitor together.

A conversation belongs to the member who started it. Its messages are parts
the web app renders: text, the readings in question, a design, a test and a
proposal to start. The agent that answers is either the hosted assistant,
which the server runs with an Anthropic API key, or an agent key a member
connected, such as Claude Code on their own computer.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base
from .dojo import document


class DesignConversation(Base):
    __tablename__ = "design_conversations"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    member_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # The agent that answers. Revoking its key leaves the conversation open
    # for the member to connect another.
    agent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    # 'idle' waits for the member, 'waiting' for the agent, 'working' while the
    # hosted assistant runs and 'failed' when its last run stopped short.
    state: Mapped[str] = mapped_column(Text, nullable=False, default="idle")
    problem: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When the member's latest message began waiting for the agent.
    waiting_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(
            "state IN ('idle', 'waiting', 'working', 'failed')",
            name="ck_design_conversation_state",
        ),
        Index("ix_design_conversations_member", "member_id", "updated_at"),
        Index("ix_design_conversations_agent", "agent_id", "updated_at"),
    )


class DesignMessage(Base):
    __tablename__ = "design_messages"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("design_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 'member' or 'agent'; the name is kept as text so it outlives its author.
    author: Mapped[str] = mapped_column(Text, nullable=False)
    author_name: Mapped[str] = mapped_column(Text, nullable=False)
    parts: Mapped[Any] = mapped_column(document(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(
            "author IN ('member', 'agent')", name="ck_design_message_author"
        ),
        Index("ix_design_messages_conversation", "conversation_id", "id"),
    )
