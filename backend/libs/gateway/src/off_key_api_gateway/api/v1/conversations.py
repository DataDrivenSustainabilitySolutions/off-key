"""Chats: a member asks an agent about the data or works out a monitor with it.

The hosted assistant answers from the server when it has an Anthropic API key.
An agent key a member connected, such as Claude Code on their computer, reads
and answers the conversations it is named in, here or through MCP.
"""

from fastapi import APIRouter, Depends, Query, Request, Response
from off_key_core.auth.agents import OPEN_TO_AGENTS
from off_key_core.auth.permissions import Permission
from off_key_core.db.models import Agent, User
from off_key_core.schemas.conversations import (
    AssistantStatus,
    ConversationAgent,
    ConversationCreate,
    ConversationSummary,
    ConversationUpdate,
    ConversationView,
    MessageCreate,
    MessageView,
)
from off_key_domain.services.pipelines.conversations import ConversationService

from ...providers import get_conversation_service
from ..access import current_member, require_permission
from ..errors import DomainErrorRoute

router = APIRouter(
    route_class=DomainErrorRoute,
    dependencies=[Depends(require_permission(Permission.manage_monitors))],
)
caller_may_design = require_permission(Permission.manage_monitors)


def _assistant(request: Request):
    return request.app.state.assistant


@router.get("/assistant", response_model=AssistantStatus)
async def assistant_status(request: Request):
    """Whether the server can run the assistant, and which model it runs."""
    return _assistant(request).status()


@router.get("/agents", response_model=list[ConversationAgent])
async def conversation_agents(
    member: User = Depends(current_member),
    service: ConversationService = Depends(get_conversation_service),
):
    """The agent keys a member may name to answer a conversation: those they made."""
    return await service.agents(member)


@router.get("", response_model=list[ConversationSummary], openapi_extra=OPEN_TO_AGENTS)
async def list_conversations(
    caller: User | Agent = Depends(caller_may_design),
    service: ConversationService = Depends(get_conversation_service),
):
    """The member's own conversations, or a key's to answer, newest first."""
    return await service.listed(caller)


@router.post("", response_model=ConversationView, status_code=201)
async def create_conversation(
    change: ConversationCreate,
    request: Request,
    member: User = Depends(current_member),
    service: ConversationService = Depends(get_conversation_service),
):
    """Start a conversation, answered by the hosted assistant or an agent key.

    With a first message, the hosted assistant starts its reply at once.
    """
    view = await service.create(member, change)
    if change.message and view.responder == "assistant":
        _assistant(request).reply(view.id)
    return view


@router.get(
    "/{conversation_id}", response_model=ConversationView, openapi_extra=OPEN_TO_AGENTS
)
async def get_conversation(
    conversation_id: str,
    after: int | None = Query(
        None, description="Only messages newer than this message id."
    ),
    caller: User | Agent = Depends(caller_may_design),
    service: ConversationService = Depends(get_conversation_service),
):
    """A conversation and its messages."""
    return await service.read(caller, conversation_id, after)


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageView,
    status_code=201,
    openapi_extra=OPEN_TO_AGENTS,
)
async def post_message(
    conversation_id: str,
    message: MessageCreate,
    request: Request,
    caller: User | Agent = Depends(caller_may_design),
    service: ConversationService = Depends(get_conversation_service),
):
    """Add a message as the member, or as the agent the conversation names.

    A member's message to the hosted assistant starts its reply. 409 while the
    assistant is still answering.
    """
    view, hosted = await service.post(caller, conversation_id, message)
    if hosted:
        _assistant(request).reply(conversation_id)
    return view


@router.patch("/{conversation_id}", response_model=ConversationView)
async def update_conversation(
    conversation_id: str,
    change: ConversationUpdate,
    request: Request,
    member: User = Depends(current_member),
    service: ConversationService = Depends(get_conversation_service),
):
    """Rename a conversation or change the agent that answers it.

    Handing a conversation that waits for an answer to the hosted assistant
    starts its reply.
    """
    view = await service.update(member, conversation_id, change)
    handed = change.responder is not None and view.responder == "assistant"
    if handed and view.state == "waiting":
        _assistant(request).reply(conversation_id)
    return view


@router.delete("/{conversation_id}", status_code=204, response_class=Response)
async def delete_conversation(
    conversation_id: str,
    member: User = Depends(current_member),
    service: ConversationService = Depends(get_conversation_service),
):
    """Delete a conversation and its messages. Designs it led to stay."""
    await service.delete(member, conversation_id)
    return Response(status_code=204)
