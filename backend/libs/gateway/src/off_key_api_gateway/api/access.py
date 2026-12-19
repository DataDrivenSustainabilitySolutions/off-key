"""Who is calling, checked against the account as it is now on every request.

A caller is a member with a token, or an agent with a key. A key is refused on
every route that does not open itself to keys.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from off_key_core.auth.agents import (
    AGENT_KEY_PREFIX,
    agent_key_digest,
    agent_refusal,
    is_agent_key,
)
from off_key_core.auth.demo import DEMO_VIEWER_PERMISSIONS, DEMO_VIEWER_ROLE
from off_key_core.auth.ingest_tokens import (
    INGEST_TOKEN_PREFIX,
    ingest_token_digest,
    is_ingest_token,
)
from off_key_core.auth.permissions import Permission
from off_key_core.auth.tokens import (
    InvalidAccessToken,
    access_token_digest,
    decode_access_token,
)
from off_key_core.db.models import (
    Agent,
    IngestToken,
    RememberedSession,
    RevokedAccessToken,
    User,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..providers import RequestSession

# Declared once so the OpenAPI document names the scheme and every protected
# operation lists it, instead of an "authorization" parameter that generated
# clients and agent tools would ask the caller to fill in.
bearer = HTTPBearer(
    scheme_name="bearerAuth",
    bearerFormat="JWT",
    description=(
        "Access token from `POST /v1/auth/login`, sent as "
        "`Authorization: Bearer <token>`. An agent sends its key the same way. "
        f"A key starts with `{AGENT_KEY_PREFIX}` and reaches only the operations "
        "marked `x-agent-access`: `any` for every key, `start` for a key that "
        f"may start monitoring services. Scoped push ingest tokens start with "
        f"`{INGEST_TOKEN_PREFIX}` and reach only `/v1/ingest` endpoints."
    ),
    auto_error=False,
)

_INGEST_LAST_USED_DEBOUNCE = timedelta(seconds=60)

HOSTED_AGENT_SCOPE = "off_key.hosted_agent"
"""ASGI scope key naming the hosted assistant's agent. Only the server's own
in-process client sets it (`assistant.as_hosted_agent`); no HTTP request can."""
HOSTED_MEMBER_SCOPE = "off_key.hosted_member"
"""ASGI scope key naming the member the hosted assistant answers, set beside
`HOSTED_AGENT_SCOPE`. The assistant may do only what that member may."""


@dataclass(frozen=True)
class ActingFor:
    """The member a hosted assistant's request answers, as the account is now."""

    member_id: int
    permissions: frozenset[Permission]


def acting_for(request: Request) -> ActingFor | None:
    """The member the hosted assistant acts for in this request, if it is one."""
    return getattr(request.state, "acting_for", None)


async def signed_in_member(token: str, session: AsyncSession) -> User:
    """The member a token names, checked against the account as it is now."""
    try:
        claims = decode_access_token(token)
    except InvalidAccessToken as exc:
        detail = (
            "Invalid or expired access token"
            if exc.kind == "token"
            else "Invalid access token"
        )
        raise HTTPException(401, detail) from exc
    statement = select(User).where(
        User.id == claims.user_id,
        User.email == claims.sub,
        ~select(RevokedAccessToken.token_hash)
        .where(RevokedAccessToken.token_hash == access_token_digest(token))
        .exists(),
    )
    if claims.session_family is not None:
        statement = statement.where(
            select(RememberedSession.token_hash)
            .where(
                RememberedSession.family_id == claims.session_family,
                RememberedSession.user_id == claims.user_id,
                # A token never outlasts the sign-in it was issued for.
                RememberedSession.expires_at > func.now(),
            )
            .exists()
        )
    user = await session.scalar(statement)
    if (
        user is None
        or not user.is_verified
        or not user.is_active
        or user.session_version != claims.session_version
    ):
        raise HTTPException(401, "This session is no longer valid")
    return user


async def agent_by_key(key: str, session: AsyncSession) -> Agent | None:
    """The agent holding a key; a revoked key names nobody."""
    return await session.scalar(
        select(Agent).where(Agent.key_hash == agent_key_digest(key))
    )


async def current_ingest_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = RequestSession,
) -> IngestToken:
    """Authenticate a scoped ingest token; refuses member JWTs and agent keys."""
    if credentials is None or not is_ingest_token(credentials.credentials):
        raise HTTPException(401, "A valid scoped ingest token is required")
    token = await session.scalar(
        select(IngestToken).where(
            IngestToken.token_hash == ingest_token_digest(credentials.credentials)
        )
    )
    now = datetime.now(UTC)
    if token is None or (token.expires_at is not None and token.expires_at <= now):
        raise HTTPException(401, "This ingest token is invalid or expired")
    if (
        token.last_used_at is None
        or (now - token.last_used_at) >= _INGEST_LAST_USED_DEBOUNCE
    ):
        token.last_used_at = now
        await session.flush()
    session.expunge(token)
    return token


async def current_caller(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = RequestSession,
) -> User | Agent:
    """The signed-in member, or an agent on a route that is open to keys.

    An agent is detached from the request's session: a service that rolls
    back part of its work still knows which key called.
    """
    if (hosted := request.scope.get(HOSTED_AGENT_SCOPE)) is not None:
        return await _hosted_agent(
            request, hosted, request.scope.get(HOSTED_MEMBER_SCOPE), session
        )
    if credentials is None:
        raise HTTPException(401, "Sign in to continue")
    if is_ingest_token(credentials.credentials):
        raise HTTPException(401, "An ingest token can only call /v1/ingest endpoints")
    if is_agent_key(credentials.credentials):
        agent = await agent_by_key(credentials.credentials, session)
        if agent is None:
            raise HTTPException(401, "This key is not valid")
        refusal = agent_refusal(request.scope.get("route"), starts=agent.starts)
        if refusal:
            raise HTTPException(403, refusal)
        session.expunge(agent)
        return agent
    member = await signed_in_member(credentials.credentials, session)
    if getattr(request.state, "demo_guest", False) and (
        member.role != DEMO_VIEWER_ROLE
        or set(member.permissions) != DEMO_VIEWER_PERMISSIONS
    ):
        # A guest browses as the demo viewer. Its role and permissions are
        # checked on every request, even while the viewer's token is cached.
        raise HTTPException(503, "The public demo is unavailable right now.")
    return member


async def _hosted_agent(
    request: Request, agent_id: int, member_id: int | None, session: AsyncSession
) -> Agent:
    agent = await session.get(Agent, agent_id)
    if agent is None or not agent.hosted:
        raise HTTPException(401, "The assistant is not available")
    member = await session.get(User, member_id) if member_id is not None else None
    if member is None or not member.is_active or not member.is_verified:
        raise HTTPException(401, "The member this answer is for is no longer here")
    refusal = agent_refusal(request.scope.get("route"), starts=agent.starts)
    if refusal:
        raise HTTPException(403, refusal)
    request.state.acting_for = ActingFor(member.id, frozenset(member.permissions))
    session.expunge(agent)
    return agent


async def current_member(caller: User | Agent = Depends(current_caller)) -> User:
    """A person. A key is refused here even on a route that is open to keys."""
    if isinstance(caller, Agent):
        raise HTTPException(403, "This needs a member, not a key for an agent")
    return caller


async def current_agent(caller: User | Agent = Depends(current_caller)) -> Agent:
    if not isinstance(caller, Agent):
        raise HTTPException(403, "Only a key for an agent can ask this")
    return caller


def member_id(caller: User | Agent) -> int | None:
    """Who a record names as its creator. An agent is not a member, so none."""
    return None if isinstance(caller, Agent) else caller.id


def agent_of(caller: User | Agent) -> Agent | None:
    """The agent a record names beside its member, when a key made it."""
    return caller if isinstance(caller, Agent) else None


def caller_key(caller: User | Agent, request: Request) -> str:
    """What a rate limit counts a caller by. An agent never shares a member's,
    and the hosted assistant counts separately for each member it answers."""
    if not isinstance(caller, Agent):
        return str(caller.id)
    member = acting_for(request)
    suffix = f"-for-{member.member_id}" if member else ""
    return f"agent-{caller.id}{suffix}"


def _refuse_without(
    permission: Permission, caller: User | Agent, request: Request
) -> None:
    """A key has no permissions of its own: the route it calls says what it is
    open to, and current_caller has checked that. The hosted assistant also
    needs the permission of the member it answers."""
    if isinstance(caller, Agent):
        member = acting_for(request)
        if member is not None and permission not in member.permissions:
            raise HTTPException(
                403,
                f"The member this answer is for lacks the {permission} permission",
            )
        return
    if permission not in caller.permissions:
        raise HTTPException(403, f"This needs the {permission} permission")


@cache
def require_permission(permission: Permission):
    """One dependency per permission, so access tests can tell them apart."""

    async def holds_permission(
        request: Request,
        caller: User | Agent = Depends(current_caller),
    ) -> User | Agent:
        _refuse_without(permission, caller, request)
        return caller

    holds_permission.__name__ = f"require_{permission}"
    return holds_permission


@cache
def writes_require(permission: Permission):
    """Every member reads; changing anything needs ``permission``."""

    async def reads_open_writes_checked(
        request: Request,
        caller: User | Agent = Depends(current_caller),
    ) -> None:
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            _refuse_without(permission, caller, request)

    reads_open_writes_checked.__name__ = f"writes_require_{permission}"
    return reads_open_writes_checked
