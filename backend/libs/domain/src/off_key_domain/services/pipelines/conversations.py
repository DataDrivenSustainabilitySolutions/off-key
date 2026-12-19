"""Chats between a member and the agent that answers them."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from off_key_core.auth.agents import AgentStarts, agent_key_digest, new_agent_key
from off_key_core.config.assistant import get_assistant_settings
from off_key_core.db.components import ComponentReplay, LibraryComponent
from off_key_core.db.locks import MEMBERSHIP_LOCK
from off_key_core.db.models import (
    Agent,
    DesignConversation,
    DesignMessage,
    HostedAgent,
    User,
)
from off_key_core.schemas.conversations import (
    ComponentPart,
    ConversationAgent,
    ConversationCreate,
    ConversationState,
    ConversationSummary,
    ConversationUpdate,
    ConversationView,
    MessageCreate,
    MessageView,
    ReplayPart,
    StepsPart,
    TextPart,
)
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...errors import ConflictError, NotFoundError, ValidationError
from ..components.library import visible

HOSTED_AGENT = "Aberration assistant"
MAX_CONVERSATIONS = 200
MAX_MESSAGES = 400
LISTED = 50
# How long the hosted assistant may take to pick up a message before the
# conversation shows that it did not start.
START_LIMIT = timedelta(minutes=2)
STOPPED = "The assistant stopped before it answered. Send your message again."
NOT_STARTED = "The assistant did not start on your message. Send it again."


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
        return "New chat"
    return words if len(words) <= 60 else words[:59].rstrip() + "…"


class ConversationService:
    def __init__(self, session: AsyncSession, run_minutes: int | None = None):
        self.session = session
        self.run_minutes = (
            get_assistant_settings().ASSISTANT_RUN_MINUTES
            if run_minutes is None
            else run_minutes
        )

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
            taken = set(
                await self.session.scalars(
                    select(func.lower(Agent.name)).where(
                        func.lower(Agent.name).startswith(HOSTED_AGENT.lower())
                    )
                )
            )
            name = next(
                candidate
                for candidate in (
                    HOSTED_AGENT if n == 1 else f"{HOSTED_AGENT} {n}"
                    for n in range(1, len(taken) + 2)
                )
                if candidate.lower() not in taken
            )
            agent = Agent(
                name=name,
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

    async def agents(self, member: User) -> list[ConversationAgent]:
        """The keys a member may name to answer, by name: those they made."""
        rows = await self.session.execute(
            select(Agent.id, Agent.name)
            .where(Agent.hosted.is_(False), Agent.created_by_id == member.id)
            .order_by(func.lower(Agent.name), Agent.id)
        )
        return [ConversationAgent(id=id, name=name) for id, name in rows]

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
        if change.message:
            self._check_parts(member, change.message)
        agent = await self._responder(member, change.responder, change.agent_id)
        conversation = DesignConversation(
            id=uuid4().hex,
            title=change.title or _title(change.message),
            member_id=member.id,
            agent_id=agent.id,
            state="waiting" if change.message else "idle",
            waiting_since=_now() if change.message else None,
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
        self._check_parts(caller, message)
        conversation, agent = await self._open(caller, conversation_id)
        if isinstance(caller, Agent):
            await self._check_components(caller, message)
        count = await self.session.scalar(
            select(func.count())
            .select_from(DesignMessage)
            .where(DesignMessage.conversation_id == conversation.id)
        )
        if (count or 0) >= MAX_MESSAGES:
            raise ConflictError("This conversation is full. Start a new one to go on.")
        by_member = not isinstance(caller, Agent)
        if by_member:
            await self._claim_for_member(conversation.id)
        item = self._message(conversation, caller, message)
        self.session.add(item)
        if not by_member:
            await self.session.execute(
                update(DesignConversation)
                .where(
                    DesignConversation.id == conversation.id,
                    DesignConversation.state != "working",
                )
                .values(state="idle", updated_at=_now())
            )
        await self.session.commit()
        await self.session.refresh(item)
        hosted = by_member and agent is not None and agent.hosted
        return MessageView.model_validate(item), hosted

    async def _claim_for_member(self, conversation_id: str) -> None:
        """Hand the turn back to the agent, unless its reply is still running.

        A reply that ran past the limit counts as stopped, e.g. by a crash.
        """
        stale = _now() - timedelta(minutes=self.run_minutes)
        claimed = await self.session.scalar(
            update(DesignConversation)
            .where(
                DesignConversation.id == conversation_id,
                or_(
                    DesignConversation.state != "working",
                    DesignConversation.run_started_at < stale,
                ),
            )
            .values(
                state="waiting",
                problem=None,
                run_started_at=None,
                waiting_since=_now(),
                updated_at=_now(),
            )
            .returning(DesignConversation.id)
        )
        if claimed is None:
            raise ConflictError(
                "The assistant is still answering. Wait for its reply, then write."
            )

    async def update(
        self, member: User, conversation_id: str, change: ConversationUpdate
    ) -> ConversationView:
        conversation, _ = await self._open(member, conversation_id)
        if change.title is not None:
            conversation.title = change.title
        if change.responder is not None:
            if self._answering(conversation, _now()):
                raise ConflictError(
                    "The assistant is still answering. Change who answers once "
                    "it has replied."
                )
            agent = await self._responder(member, change.responder, change.agent_id)
            conversation.agent_id = agent.id
        conversation.updated_at = _now()
        await self.session.commit()
        return await self.read(member, conversation.id)

    async def delete(self, member: User, conversation_id: str) -> None:
        conversation, _ = await self._open(member, conversation_id)
        await self.session.delete(conversation)
        await self.session.commit()

    async def start_run(self, conversation_id: str, minutes: int) -> datetime | None:
        """Mark the conversation as answered now, and answer when the run began.

        None while another run holds it. A run older than ``minutes`` counts as
        stopped and is taken over.
        """
        started = _now()
        stale = started - timedelta(minutes=minutes)
        claimed = await self.session.scalar(
            update(DesignConversation)
            .where(
                DesignConversation.id == conversation_id,
                or_(
                    DesignConversation.state != "working",
                    DesignConversation.run_started_at < stale,
                ),
            )
            .values(state="working", problem=None, run_started_at=started)
            .returning(DesignConversation.id)
        )
        await self.session.commit()
        return started if claimed is not None else None

    async def finish_run(
        self, conversation_id: str, started: datetime, problem: str | None
    ) -> None:
        """End the run that began at ``started``; a run taken over since is kept."""
        await self.session.execute(
            update(DesignConversation)
            .where(
                DesignConversation.id == conversation_id,
                DesignConversation.state == "working",
                DesignConversation.run_started_at == started,
            )
            .values(
                state="failed" if problem else "idle",
                problem=problem,
                run_started_at=None,
                updated_at=_now(),
            )
        )
        await self.session.commit()

    async def post_reply(
        self, conversation_id: str, started: datetime, message: MessageCreate
    ) -> bool:
        """Add the hosted assistant's reply, if the run that began at ``started``
        still holds the conversation; a run taken over since writes nothing."""
        agent = await self.hosted_agent()
        conversation = await self.session.scalar(
            select(DesignConversation)
            .where(
                DesignConversation.id == conversation_id,
                DesignConversation.state == "working",
                DesignConversation.run_started_at == started,
            )
            .with_for_update()
        )
        if conversation is None:
            await self.session.rollback()
            return False
        self.session.add(self._message(conversation, agent, message))
        await self.session.commit()
        return True

    async def fail_waiting(self, conversation_id: str, problem: str) -> None:
        """Show that a run could not start on a conversation waiting for it."""
        await self.session.execute(
            update(DesignConversation)
            .where(
                DesignConversation.id == conversation_id,
                DesignConversation.state == "waiting",
            )
            .values(state="failed", problem=problem, updated_at=_now())
        )
        await self.session.commit()

    async def member_of(self, conversation_id: str) -> int:
        """The member a conversation belongs to, whom the hosted assistant answers."""
        member_id = await self.session.scalar(
            select(DesignConversation.member_id).where(
                DesignConversation.id == conversation_id
            )
        )
        if member_id is None:
            raise NotFoundError("Conversation not found")
        return member_id

    async def history(self, conversation_id: str) -> list[DesignMessage]:
        """Every message, for the hosted assistant, oldest first."""
        rows = await self.session.scalars(
            select(DesignMessage)
            .where(DesignMessage.conversation_id == conversation_id)
            .order_by(DesignMessage.id)
        )
        return list(rows)

    async def _responder(
        self, member: User, responder: str, agent_id: int | None
    ) -> Agent:
        """The hosted assistant, or an agent key the member made themselves: a
        member never sends work to someone else's agent."""
        if responder == "assistant":
            return await self.hosted_agent()
        if agent_id is None:
            raise ValidationError("Choose the agent key that answers.")
        agent = await self.session.get(Agent, agent_id)
        if agent is None or agent.hosted or agent.created_by_id != member.id:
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
    def _check_parts(author: User | Agent, message: MessageCreate) -> None:
        """Refuse a member's message that claims an agent's steps or components."""
        if isinstance(author, Agent):
            return
        if any(isinstance(part, StepsPart) for part in message.parts):
            raise ValidationError("Only an agent's reply lists the steps it took.")
        if any(isinstance(part, ComponentPart | ReplayPart) for part in message.parts):
            raise ValidationError("Only an agent's reply shows a component or replay.")

    async def _check_components(self, agent: Agent, message: MessageCreate) -> None:
        """Refuse a reply that shows a version the key cannot read, or a replay
        of another version."""
        for part in message.parts:
            if not isinstance(part, ComponentPart | ReplayPart):
                continue
            row = await self.session.get(LibraryComponent, part.component_id)
            if row is None or not visible(agent, row):
                raise ValidationError(f"No component {part.component_id}")
            if isinstance(part, ReplayPart):
                replay = await self.session.get(ComponentReplay, part.replay_id)
                if replay is None or replay.component_id != row.id:
                    raise ValidationError(
                        f"No replay {part.replay_id} of {part.component_id}"
                    )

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

    def _answering(self, conversation: DesignConversation, now: datetime) -> bool:
        """Whether a run holds the conversation and is still within its limit."""
        return (
            conversation.state == "working"
            and conversation.run_started_at is not None
            and conversation.run_started_at >= now - timedelta(minutes=self.run_minutes)
        )

    def _summary(
        self, conversation: DesignConversation, agent: Agent | None
    ) -> ConversationSummary:
        hosted = agent is not None and agent.hosted
        state, problem = conversation.state, conversation.problem
        now = _now()
        if state == "working" and not self._answering(conversation, now):
            state, problem = "failed", STOPPED
        elif (
            hosted
            and state == "waiting"
            and conversation.waiting_since is not None
            and conversation.waiting_since < now - START_LIMIT
        ):
            state, problem = "failed", NOT_STARTED
        return ConversationSummary(
            id=conversation.id,
            title=conversation.title,
            responder="assistant" if hosted else "agent",
            agent_id=agent.id if agent is not None and not hosted else None,
            agent_name=agent.name if agent else None,
            state=cast(ConversationState, state),
            problem=problem,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )
