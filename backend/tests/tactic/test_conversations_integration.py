"""Design conversations through the API's routes against real PostgreSQL."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import Request
from off_key_api_gateway.api.assistant import Assistant, as_hosted_agent
from off_key_api_gateway.api.hosted_scope import (
    HOSTED_AGENT_SCOPE,
    HOSTED_MEMBER_SCOPE,
)
from off_key_api_gateway.api.rate_limiter import limit_key
from off_key_core.auth.agents import agent_key_digest, new_agent_key
from off_key_core.config.assistant import AssistantSettings
from off_key_core.db.models import (
    Agent,
    AgentOwner,
    DesignConversation,
    DesignMessage,
    HostedAgent,
    MemberRole,
    User,
)
from off_key_core.schemas.conversations import MessageCreate
from off_key_domain.services.accounts.agents import AgentService
from off_key_domain.services.pipelines.conversations import ConversationService
from sqlalchemy import update

from tests.support.env import set_auth_env
from tests.support.gateway import gateway_app
from tests.support.http import asgi_client
from tests.support.tokens import access_token

PATH = "/v1/conversations"
KEY = new_agent_key()
OTHER_KEY = new_agent_key()


def said(text: str) -> dict:
    return {"parts": [{"type": "text", "text": text}]}


class Model:
    """Stands in for Anthropic: answers each call with the next prepared turn."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    async def create(self, **request):
        self.requests.append({**request, "messages": list(request["messages"])})
        return self.turns.pop(0)

    async def close(self):
        return None


def turn(stop_reason: str, *blocks) -> SimpleNamespace:
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks))


def text(value: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=value)


def tool(name: str, arguments: dict, id: str = "call_1") -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id, name=name, input=arguments)


@pytest_asyncio.fixture
async def conversations(member_database, monkeypatch):
    set_auth_env(monkeypatch)
    engine, sessions = member_database
    async with engine.begin() as connection:
        for table in (
            Agent,
            AgentOwner,
            HostedAgent,
            DesignConversation,
            DesignMessage,
        ):
            await connection.run_sync(table.__table__.create)
    async with sessions() as session:
        await session.execute(
            update(MemberRole)
            .where(MemberRole.id == "user")
            .values(permissions=["manage_monitors"])
        )
        members = [
            User(
                id=index,
                email=f"m{index}@example.test",
                hashed_password="h",
                role="user",
                is_active=True,
                is_verified=True,
                session_version=0,
            )
            for index in (1, 2)
        ]
        session.add_all(members)
        await session.flush()
        session.add_all(
            [
                Agent(
                    id=10,
                    name="Claude Code",
                    key_hash=agent_key_digest(KEY),
                    key_hint="abcd",
                    created_by="m1@example.test",
                ),
                Agent(
                    id=11,
                    name="Other",
                    key_hash=agent_key_digest(OTHER_KEY),
                    key_hint="efgh",
                    created_by="m2@example.test",
                ),
                Agent(
                    id=12,
                    name="Same address",
                    key_hash=agent_key_digest(new_agent_key()),
                    key_hint="ijkl",
                    created_by="m1@example.test",
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                AgentOwner(agent_id=10, member_id=1),
                AgentOwner(agent_id=11, member_id=2),
                AgentOwner(agent_id=12, member_id=2),
            ]
        )
        await session.commit()
    app = gateway_app(sessions=sessions)

    def with_model(model=None):
        app.state.assistant = Assistant(
            app, AssistantSettings(), sessions=sessions, client=model
        )
        return app.state.assistant

    with_model()
    headers = {
        "member": {"Authorization": f"Bearer {access_token(members[0])}"},
        "stranger": {"Authorization": f"Bearer {access_token(members[1])}"},
        "key": {"Authorization": f"Bearer {KEY}"},
        "other key": {"Authorization": f"Bearer {OTHER_KEY}"},
    }
    return SimpleNamespace(
        app=app, sessions=sessions, headers=headers, with_model=with_model
    )


@pytest.mark.asyncio
async def test_without_an_api_key_the_assistant_says_why_it_cannot_answer(
    conversations,
):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        status = await client.get(f"{PATH}/assistant", headers=by["member"])
        assert status.json()["available"] is False
        created = await client.post(
            PATH,
            json={"responder": "assistant", "message": said("Watch the pump.")},
            headers=by["member"],
        )
        assert created.status_code == 201
        assert created.json()["title"] == "Watch the pump."
        await conversations.app.state.assistant.drained()
        read = await client.get(f"{PATH}/{created.json()['id']}", headers=by["member"])
    assert read.json()["state"] == "failed"
    assert "ANTHROPIC_API_KEY" in read.json()["problem"]
    assert [message["author"] for message in read.json()["messages"]] == ["member"]


@pytest.mark.asyncio
async def test_the_assistant_replies_with_what_it_attached(conversations):
    model = Model(
        turn(
            "tool_use",
            text("Let me look."),
            tool(
                "attach_to_reply",
                {
                    "reading_ids": ["pump/temperature"],
                    "question": "Which pump?",
                    "options": ["Pump 1", "Pump 2"],
                },
            ),
            tool("no_such_tool", {}, id="call_2"),
            tool(
                "attach_to_reply",
                {"question": "Which?", "options": ["", "Pump 2"]},
                id="call_3",
            ),
        ),
        turn("end_turn", text("I found the pump's temperature. Which pump is it?")),
    )
    assistant = conversations.with_model(model)
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH,
            json={"responder": "assistant", "message": said("Watch the pump.")},
            headers=by["member"],
        )
        await assistant.drained()
        read = await client.get(f"{PATH}/{created.json()['id']}", headers=by["member"])
    body = read.json()
    assert body["state"] == "idle" and body["problem"] is None
    assert body["responder"] == "assistant"
    reply = body["messages"][-1]
    assert reply["author"] == "agent"
    assert reply["author_name"] == "Aberration assistant"
    assert reply["parts"] == [
        {"type": "text", "text": "I found the pump's temperature. Which pump is it?"},
        {"type": "readings", "reading_ids": ["pump/temperature"]},
        {"type": "choices", "question": "Which pump?", "options": ["Pump 1", "Pump 2"]},
    ]
    results = model.requests[1]["messages"][-1]["content"]
    assert [result["is_error"] for result in results] == [False, True, True]
    assert model.requests[0]["messages"][0] == {
        "role": "user",
        "content": "Watch the pump.",
    }
    offered = {schema["name"] for schema in model.requests[0]["tools"]}
    assert "attach_to_reply" in offered
    assert not offered & {"reply_to_conversation", "start_monitor"}


@pytest.mark.asyncio
async def test_a_refusal_becomes_a_plain_reply(conversations):
    assistant = conversations.with_model(Model(turn("refusal")))
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH,
            json={"responder": "assistant", "message": said("Watch the pump.")},
            headers=by["member"],
        )
        await assistant.drained()
        read = await client.get(f"{PATH}/{created.json()['id']}", headers=by["member"])
    assert read.json()["state"] == "idle"
    assert read.json()["messages"][-1]["parts"][0]["text"].startswith("I can't help")


@pytest.mark.asyncio
async def test_a_member_sees_only_their_own_conversations(conversations):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH, json={"responder": "agent", "agent_id": 10}, headers=by["member"]
        )
        mine = created.json()["id"]
        assert created.json()["state"] == "idle"
        assert created.json()["title"] == "New chat"
        listed = await client.get(PATH, headers=by["stranger"])
        assert listed.json() == []
        for method, path, body in (
            ("GET", f"{PATH}/{mine}", None),
            ("POST", f"{PATH}/{mine}/messages", said("Hi")),
            ("PATCH", f"{PATH}/{mine}", {"title": "Mine now"}),
            ("DELETE", f"{PATH}/{mine}", None),
        ):
            answer = await client.request(
                method, path, json=body, headers=by["stranger"]
            )
            assert answer.status_code == 404, (method, path)
        renamed = await client.patch(
            f"{PATH}/{mine}", json={"title": "Pump watch"}, headers=by["member"]
        )
        assert renamed.json()["title"] == "Pump watch"
        listed = await client.get(PATH, headers=by["member"])
        assert [item["title"] for item in listed.json()] == ["Pump watch"]
        deleted = await client.delete(f"{PATH}/{mine}", headers=by["member"])
        assert deleted.status_code == 204
        assert (await client.get(PATH, headers=by["member"])).json() == []


@pytest.mark.asyncio
async def test_an_agent_key_answers_the_conversations_that_name_it(conversations):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH,
            json={
                "responder": "agent",
                "agent_id": 10,
                "message": said("Watch the pump."),
            },
            headers=by["member"],
        )
        conversation = created.json()["id"]
        assert created.json()["state"] == "waiting"
        assert created.json()["agent_name"] == "Claude Code"
        keys = await client.get(f"{PATH}/agents", headers=by["member"])
        assert keys.json() == [{"id": 10, "name": "Claude Code"}]
        listed = await client.get(PATH, headers=by["key"])
        assert [item["id"] for item in listed.json()] == [conversation]
        assert (await client.get(PATH, headers=by["other key"])).json() == []
        refused = await client.get(f"{PATH}/{conversation}", headers=by["other key"])
        assert refused.status_code == 404
        first = created.json()["messages"][0]["id"]
        reply = await client.post(
            f"{PATH}/{conversation}/messages",
            json={
                "parts": [
                    {"type": "text", "text": "Which pump?"},
                    {"type": "choices", "question": "Which?", "options": ["1", "2"]},
                ]
            },
            headers=by["key"],
        )
        assert reply.status_code == 201
        newer = await client.get(
            f"{PATH}/{conversation}", params={"after": first}, headers=by["member"]
        )
        # Only the member may rename, delete or change who answers.
        renamed = await client.patch(
            f"{PATH}/{conversation}", json={"title": "Mine"}, headers=by["key"]
        )
    assert newer.json()["state"] == "idle"
    assert [message["author_name"] for message in newer.json()["messages"]] == [
        "Claude Code"
    ]
    assert renamed.status_code == 403


@pytest.mark.asyncio
async def test_handing_a_waiting_conversation_to_the_assistant_starts_its_reply(
    conversations,
):
    assistant = conversations.with_model(Model(turn("end_turn", text("On it."))))
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH,
            json={
                "responder": "agent",
                "agent_id": 10,
                "message": said("Watch the pump."),
            },
            headers=by["member"],
        )
        conversation = created.json()["id"]
        handed = await client.patch(
            f"{PATH}/{conversation}",
            json={"responder": "assistant"},
            headers=by["member"],
        )
        assert handed.status_code == 200
        await assistant.drained()
        read = await client.get(f"{PATH}/{conversation}", headers=by["member"])
    assert read.json()["state"] == "idle"
    assert [message["author_name"] for message in read.json()["messages"]][-1] == (
        "Aberration assistant"
    )


@pytest.mark.asyncio
async def test_a_member_waits_while_the_assistant_answers(conversations):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH, json={"responder": "assistant"}, headers=by["member"]
        )
        conversation = created.json()["id"]
        async with conversations.sessions() as session:
            service = ConversationService(session)
            assert await service.start_run(conversation, 20)
            assert not await service.start_run(conversation, 20)
        refused = await client.post(
            f"{PATH}/{conversation}/messages",
            json=said("Hello?"),
            headers=by["member"],
        )
        assert refused.status_code == 409
        changed = await client.patch(
            f"{PATH}/{conversation}",
            json={"responder": "agent", "agent_id": 10},
            headers=by["member"],
        )
        assert changed.status_code == 409
        async with conversations.sessions() as session:
            # A run that died without finishing, e.g. with its process.
            await session.execute(
                update(DesignConversation)
                .where(DesignConversation.id == conversation)
                .values(run_started_at=datetime.now(UTC) - timedelta(hours=1))
            )
            await session.commit()
        await conversations.app.state.assistant.drained()
        # A run past its limit no longer holds who answers.
        unlocked = await client.patch(
            f"{PATH}/{conversation}",
            json={"responder": "assistant"},
            headers=by["member"],
        )
        assert unlocked.status_code == 200
        again = await client.post(
            f"{PATH}/{conversation}/messages",
            json=said("Hello?"),
            headers=by["member"],
        )
        assert again.status_code == 201
        await conversations.app.state.assistant.drained()
        read = await client.get(f"{PATH}/{conversation}", headers=by["member"])
    # The new reply ran: without an API key it says why.
    assert read.json()["state"] == "failed"


@pytest.mark.asyncio
async def test_only_the_server_signs_in_as_the_hosted_assistant(conversations):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH, json={"responder": "assistant"}, headers=by["member"]
        )
        conversation = created.json()["id"]
    async with conversations.sessions() as session:
        hosted = await ConversationService(session).hosted_agent()
        await session.commit()
        listed = await AgentService(session).list()
    assert hosted.hosted
    # Members never see or manage it with the keys.
    assert [agent.name for agent in listed] == ["Claude Code", "Other", "Same address"]
    hosted_app = as_hosted_agent(conversations.app, hosted.id, 1)
    async with asgi_client(hosted_app) as client:
        read = await client.get(f"{PATH}/{conversation}")
        refused = await client.delete(f"{PATH}/{conversation}")
    assert read.status_code == 200
    assert refused.status_code == 403
    async with asgi_client(as_hosted_agent(conversations.app, 10, 1)) as client:
        assert (await client.get(f"{PATH}/{conversation}")).status_code == 401
    async with asgi_client(as_hosted_agent(conversations.app, hosted.id, 99)) as client:
        assert (await client.get(f"{PATH}/{conversation}")).status_code == 401


@pytest.mark.asyncio
async def test_the_assistant_may_do_only_what_its_member_may(conversations):
    async with conversations.sessions() as session:
        hosted = await ConversationService(session).hosted_agent()
        await session.commit()
    # The member holds manage_monitors but not use_dojo.
    async with asgi_client(as_hosted_agent(conversations.app, hosted.id, 1)) as client:
        listed = await client.get(PATH)
        refused = await client.post("/v1/dojo/datasets/csv", json={})
    assert listed.status_code == 200
    assert refused.status_code == 403
    assert "use_dojo" in refused.json()["detail"]


@pytest.mark.asyncio
async def test_the_assistant_is_not_offered_what_acts_on_every_members_work(
    conversations,
):
    model = Model(turn("end_turn", text("Hello.")))
    assistant = conversations.with_model(model)
    async with asgi_client(conversations.app) as client:
        await client.post(
            PATH,
            json={"responder": "assistant", "message": said("Hi")},
            headers=conversations.headers["member"],
        )
        await assistant.drained()
    offered = {schema["name"] for schema in model.requests[0]["tools"]}
    assert not offered & {"delete_mine", "withdraw_proposal", "list_my_tests"}


@pytest.mark.asyncio
async def test_a_member_names_only_an_agent_key_they_made(conversations):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        theirs = await client.post(
            PATH, json={"responder": "agent", "agent_id": 11}, headers=by["member"]
        )
        # A key is matched by who made it, not by an address someone reused.
        same_address = await client.post(
            PATH, json={"responder": "agent", "agent_id": 12}, headers=by["member"]
        )
        mine = await client.post(
            PATH, json={"responder": "agent", "agent_id": 10}, headers=by["member"]
        )
        handed = await client.patch(
            f"{PATH}/{mine.json()['id']}",
            json={"responder": "agent", "agent_id": 11},
            headers=by["member"],
        )
    assert theirs.status_code == 404
    assert same_address.status_code == 404
    assert mine.status_code == 201
    assert handed.status_code == 404


@pytest.mark.asyncio
async def test_a_reply_that_never_ends_shows_as_stopped(conversations):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH, json={"responder": "assistant"}, headers=by["member"]
        )
        conversation = created.json()["id"]
        long_ago = datetime.now(UTC) - timedelta(hours=1)
        for values, problem in (
            ({"state": "working", "run_started_at": long_ago}, "stopped"),
            ({"state": "waiting", "waiting_since": long_ago}, "did not start"),
        ):
            async with conversations.sessions() as session:
                await session.execute(
                    update(DesignConversation)
                    .where(DesignConversation.id == conversation)
                    .values(**values)
                )
                await session.commit()
            read = await client.get(f"{PATH}/{conversation}", headers=by["member"])
            listed = await client.get(PATH, headers=by["member"])
            assert read.json()["state"] == "failed"
            assert problem in read.json()["problem"]
            assert listed.json()[0]["state"] == "failed"


@pytest.mark.asyncio
async def test_renaming_keeps_a_message_that_never_started_shown_as_stopped(
    conversations,
):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH, json={"responder": "assistant"}, headers=by["member"]
        )
        conversation = created.json()["id"]
        async with conversations.sessions() as session:
            await session.execute(
                update(DesignConversation)
                .where(DesignConversation.id == conversation)
                .values(
                    state="waiting",
                    waiting_since=datetime.now(UTC) - timedelta(hours=1),
                )
            )
            await session.commit()
        renamed = await client.patch(
            f"{PATH}/{conversation}", json={"title": "Oven"}, headers=by["member"]
        )
    assert renamed.json()["state"] == "failed"


@pytest.mark.asyncio
async def test_a_run_taken_over_writes_no_reply(conversations):
    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH, json={"responder": "assistant"}, headers=by["member"]
        )
    conversation = created.json()["id"]
    async with conversations.sessions() as session:
        service = ConversationService(session)
        first = await service.start_run(conversation, 20)
        assert first is not None
        await session.execute(
            update(DesignConversation)
            .where(DesignConversation.id == conversation)
            .values(run_started_at=first - timedelta(hours=1))
        )
        await session.commit()
        second = await service.start_run(conversation, 20)
        assert second is not None
        late = await service.post_reply(
            conversation, first - timedelta(hours=1), MessageCreate(**said("Late"))
        )
        current = await service.post_reply(
            conversation, second, MessageCreate(**said("Now"))
        )
        written = await service.history(conversation)
    assert (late, current) == (False, True)
    assert [message.parts[0]["text"] for message in written] == ["Now"]


@pytest.mark.asyncio
async def test_the_assistant_leaves_other_members_labels_and_conclusions(
    conversations,
):
    async with conversations.sessions() as session:
        await session.execute(
            update(MemberRole)
            .where(MemberRole.id == "user")
            .values(permissions=["manage_monitors", "use_dojo"])
        )
        hosted = await ConversationService(session).hosted_agent()
        await session.commit()
    interval = {"start_at": "2026-01-01T00:00:00Z", "end_at": "2026-01-01T01:00:00Z"}
    async with asgi_client(as_hosted_agent(conversations.app, hosted.id, 1)) as client:
        replaced = await client.post(
            "/v1/dojo/datasets/any/pending-labels",
            json={"labels": [interval], "replace": True},
        )
        by_rule = await client.post(
            "/v1/dojo/datasets/any/pending-labels/by-rule",
            json={"condition": "x > 1", "replace": True},
        )
        concluded = await client.post(
            "/v1/dojo/investigations/any/entries",
            json={"kind": "conclusion", "text": "Done."},
        )
    for response in (replaced, by_rule, concluded):
        assert response.status_code == 403
        assert "assistant may not" in response.json()["detail"]


def test_shared_limits_count_the_assistant_per_member():
    def request(**scope):
        return Request(
            {"type": "http", "headers": [], "client": ("127.0.0.1", 1), **scope}
        )

    hosted = {HOSTED_AGENT_SCOPE: 5}
    assert limit_key(request(**hosted, **{HOSTED_MEMBER_SCOPE: 1})) != limit_key(
        request(**hosted, **{HOSTED_MEMBER_SCOPE: 2})
    )
    assert limit_key(request()) == "127.0.0.1"


@pytest.mark.asyncio
async def test_a_run_that_cannot_start_shows_why(conversations, monkeypatch):
    async def broken(self, conversation_id, minutes):
        raise RuntimeError("database gone")

    by = conversations.headers
    async with asgi_client(conversations.app) as client:
        created = await client.post(
            PATH, json={"responder": "assistant"}, headers=by["member"]
        )
        conversation = created.json()["id"]
        async with conversations.sessions() as session:
            await session.execute(
                update(DesignConversation)
                .where(DesignConversation.id == conversation)
                .values(state="waiting")
            )
            await session.commit()
        monkeypatch.setattr(ConversationService, "start_run", broken)
        await conversations.app.state.assistant.answer(conversation)
        read = await client.get(f"{PATH}/{conversation}", headers=by["member"])
    assert read.json()["state"] == "failed"
    assert read.json()["problem"]


@pytest.mark.asyncio
async def test_the_assistant_takes_a_free_name(conversations):
    async with conversations.sessions() as session:
        session.add(
            Agent(
                name="aberration ASSISTANT",
                key_hash=agent_key_digest(new_agent_key()),
                key_hint="ijkl",
            )
        )
        await session.commit()
        hosted = await ConversationService(session).hosted_agent()
        await session.commit()
    assert hosted.name == "Aberration assistant 2"


@pytest.mark.asyncio
async def test_only_an_agent_lists_the_steps_it_took(conversations):
    by = conversations.headers
    steps = {"type": "steps", "steps": [{"tool": "find_alarms"}]}
    async with asgi_client(conversations.app) as client:
        refused = await client.post(
            PATH,
            json={"responder": "agent", "agent_id": 10, "message": {"parts": [steps]}},
            headers=by["member"],
        )
        assert refused.status_code == 422
        created = await client.post(
            PATH, json={"responder": "agent", "agent_id": 10}, headers=by["member"]
        )
        path = f"{PATH}/{created.json()['id']}/messages"
        member = await client.post(path, json={"parts": [steps]}, headers=by["member"])
        assert member.status_code == 422
        agent = await client.post(path, json={"parts": [steps]}, headers=by["key"])
        assert agent.status_code == 201, agent.text
