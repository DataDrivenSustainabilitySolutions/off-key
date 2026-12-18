"""Design conversations between a member and the agent that answers them."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from off_key_core.auth.agents import AgentStarts, agent_key_digest, new_agent_key
from off_key_core.db.locks import MEMBERSHIP_LOCK
from off_key_core.db.models import (
    Agent,
    DesignConversation,
    DesignMessage,
    HostedAgent,
    User,
)
from off_key_core.schemas.conversations import (
    ConversationCreate,
    ConversationState,
    ConversationSummary,
    ConversationUpdate,
    ConversationView,
    MessageCreate,
    MessageView,
    TextPart,
)
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import ConflictError, NotFoundError, ValidationError

HOSTED_AGENT = "Aberration assistant"
MAX_CONVERSATIONS = 200
MAX_MESSAGES = 400
LISTED = 50


def _now() -> datetime:
    return datetime.now(UTC)


def _title(message: MessageCreate | None) -> str:
    said = (
        next((part.text for part in message.parts if isinstance(part, TextPart)), "")
        if message
        else ""
    )
    words = " ".join(said.split())
    if not words:
        return "New monitor"
    return words if len(words) <= 60 else words[:59].rstrip() + "…"


class ConversationService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def hosted_agent(self) -> Agent:
        """The assistant's own agent, made the first time it is needed.

        Its key digest belongs to a key nobody is given, so no request signs
        in as it from outside the server.
        """
        agent = await self.session.scalar(select(Agent).where(Agent.hosted))
        if agent is not None:
            return agent
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": MEMBERSHIP_LOCK}
        )
        agent = await self.session.scalar(select(Agent).where(Agent.hosted))
        if agent is None:
            key = new_agent_key() + secrets.token_urlsafe(8)
            agent = Agent(
                name=HOSTED_AGENT,
                key_hash=agent_key_digest(key),
                key_hint="none",
                starts=AgentStarts.nothing,
            )
            self.session.add(agent)
            await self.session.flush()
            self.session.add(HostedAgent(agent_id=agent.id))
            await self.session.flush()
            await self.session.refresh(agent)
        return agent

    async def listed(self, caller: User | Agent) -> list[ConversationSummary]:
        """The member's own conversations, or those a key answers, newest first."""
        owner = (
            DesignConversation.agent_id == caller.id
            if isinstance(caller, Agent)
            else DesignConversation.member_id == caller.id
        )
        rows = await self.session.execute(
            select(DesignConversation, Agent)
            .outerjoin(Agent, Agent.id == DesignConversation.agent_id)
            .where(owner)
            .order_by(DesignConversation.updated_at.desc(), DesignConversation.id)
            .limit(LISTED)
        )
        return [self._summary(conversation, agent) for conversation, agent in rows]

    async def create(
        self, member: User, change: ConversationCreate
    ) -> ConversationView:
        count = await self.session.scalar(
            select(func.count())
            .select_from(DesignConversation)
            .where(DesignConversation.member_id == member.id)
        )
        if (count or 0) >= MAX_CONVERSATIONS:
            raise ConflictError(
                f"You keep {MAX_CONVERSATIONS} conversations. Delete one before "
                "starting another."
            )
        agent = await self._responder(change.responder, change.agent_id)
        conversation = DesignConversation(
            id=uuid4().hex,
            title=change.title or _title(change.message),
            member_id=member.id,
            agent_id=agent.id,
            state="waiting" if change.message else "idle",
        )
        self.session.add(conversation)
        await self.session.flush()
        if change.message:
            self.session.add(self._message(conversation, member, change.message))
        await self.session.commit()
        return await self.read(member, conversation.id)

    async def read(
        self, caller: User | Agent, conversation_id: str, after: int | None = None
    ) -> ConversationView:
        conversation, agent = await self._open(caller, conversation_id)
        query = select(DesignMessage).where(
            DesignMessage.conversation_id == conversation.id
        )
        if after is not None:
            query = query.where(DesignMessage.id > after)
        messages = await self.session.scalars(query.order_by(DesignMessage.id))
        return ConversationView(
            **self._summary(conversation, agent).model_dump(),
            messages=[MessageView.model_validate(item) for item in messages],
        )

    async def post(
        self, caller: User | Agent, conversation_id: str, message: MessageCreate
    ) -> tuple[MessageView, bool]:
        """Add a message. Answers it and whether the hosted assistant should reply."""
        conversation, agent = await self._open(caller, conversation_id)
        count = await self.session.scalar(
            select(func.count())
            .select_from(DesignMessage)
            .where(DesignMessage.conversation_id == conversation.id)
        )
        if (count or 0) >= MAX_MESSAGES:
            raise ConflictError("This conversation is full. Start a new one to go on.")
        by_member = not isinstance(caller, Agent)
        if by_member and conversation.state == "working":
            raise ConflictError(
                "The assistant is still answering. Wait for its reply, then write."
            )
        item = self._message(conversation, caller, message)
        self.session.add(item)
        conversation.updated_at = _now()
        if by_member:
            conversation.state, conversation.problem = "waiting", None
        elif conversation.state != "working":
            conversation.state = "idle"
        await self.session.commit()
        await self.session.refresh(item)
        hosted = by_member and agent is not None and agent.hosted
        return MessageView.model_validate(item), hosted

    async def update(
        self, member: User, conversation_id: str, change: ConversationUpdate
    ) -> ConversationView:
        conversation, _ = await self._open(member, conversation_id)
        if change.title is not None:
            conversation.title = change.title
        if change.responder is not None:
            agent = await self._responder(change.responder, change.agent_id)
            conversation.agent_id = agent.id
        conversation.updated_at = _now()
        await self.session.commit()
        return await self.read(member, conversation.id)

    async def delete(self, member: User, conversation_id: str) -> None:
        conversation, _ = await self._open(member, conversation_id)
        await self.session.delete(conversation)
        await self.session.commit()

    async def start_run(self, conversation_id: str, minutes: int) -> bool:
        """Mark the conversation as answered now; false while another run holds it."""
        stale = _now() - timedelta(minutes=minutes)
        claimed = await self.session.scalar(
            update(DesignConversation)
            .where(
                DesignConversation.id == conversation_id,
                or_(
                    DesignConversation.state != "working",
                    DesignConversation.run_started_at < stale,
                ),
            )
            .values(state="working", problem=None, run_started_at=_now())
            .returning(DesignConversation.id)
        )
        await self.session.commit()
        return claimed is not None

    async def finish_run(self, conversation_id: str, problem: str | None) -> None:
        await self.session.execute(
            update(DesignConversation)
            .where(DesignConversation.id == conversation_id)
            .values(
                state="failed" if problem else "idle",
                problem=problem,
                run_started_at=None,
                updated_at=_now(),
            )
        )
        await self.session.commit()

    async def history(self, conversation_id: str) -> list[DesignMessage]:
        """Every message, for the hosted assistant, oldest first."""
        rows = await self.session.scalars(
            select(DesignMessage)
            .where(DesignMessage.conversation_id == conversation_id)
            .order_by(DesignMessage.id)
        )
        return list(rows)

    async def _responder(self, responder: str, agent_id: int | None) -> Agent:
        if responder == "assistant":
            return await self.hosted_agent()
        if agent_id is None:
            raise ValidationError("Choose the agent key that answers.")
        agent = await self.session.get(Agent, agent_id)
        if agent is None or agent.hosted:
            raise NotFoundError("Agent not found")
        return agent

    async def _open(
        self, caller: User | Agent, conversation_id: str
    ) -> tuple[DesignConversation, Agent | None]:
        row = (
            await self.session.execute(
                select(DesignConversation, Agent)
                .outerjoin(Agent, Agent.id == DesignConversation.agent_id)
                .where(DesignConversation.id == conversation_id)
            )
        ).first()
        if row is None:
            raise NotFoundError("Conversation not found")
        conversation, agent = row
        mine = (
            conversation.agent_id == caller.id
            if isinstance(caller, Agent)
            else conversation.member_id == caller.id
        )
        if not mine:
            raise NotFoundError("Conversation not found")
        return conversation, agent

    @staticmethod
    def _message(
        conversation: DesignConversation, author: User | Agent, message: MessageCreate
    ) -> DesignMessage:
        by_agent = isinstance(author, Agent)
        parts: list[dict[str, Any]] = [
            part.model_dump(mode="json", exclude_none=True) for part in message.parts
        ]
        return DesignMessage(
            conversation_id=conversation.id,
            author="agent" if by_agent else "member",
            author_name=author.name if by_agent else author.email,
            parts=parts,
        )

    @staticmethod
    def _summary(
        conversation: DesignConversation, agent: Agent | None
    ) -> ConversationSummary:
        return ConversationSummary(
            id=conversation.id,
            title=conversation.title,
            responder="assistant" if agent is not None and agent.hosted else "agent",
            agent_name=agent.name if agent else None,
            state=cast(ConversationState, conversation.state),
            problem=conversation.problem,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )
