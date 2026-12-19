"""The component library through the API's routes against real PostgreSQL.

The sandbox is a stand-in that builds any source and replays what it is told,
so these tests check the library: content addresses, versions, who sees a
draft, replays as evidence and the promotion policy. test_sandbox builds for
real.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest_asyncio
from off_key_api_gateway.providers import get_component_library
from off_key_core.auth.agents import agent_key_digest, new_agent_key
from off_key_core.config.components import ComponentSettings
from off_key_core.db.models import (
    Agent,
    AgentOwner,
    ComponentPolicyRule,
    ComponentPromotion,
    ComponentReplay,
    DesignConversation,
    DesignMessage,
    HostedAgent,
    LibraryComponent,
    MemberRole,
    Telemetry,
    User,
)
from off_key_domain.services.components.library import ComponentLibrary, content_id
from off_key_domain.services.components.sandbox import Built, Ran, Sandbox
from sqlalchemy import MetaData, update

from tests.support.env import set_auth_env
from tests.support.gateway import gateway_app
from tests.support.http import asgi_client
from tests.support.tokens import access_token

PATH = "/v1/components"
KEY = new_agent_key()
OTHER_KEY = new_agent_key()
SOURCE = "use aberration_guest::prelude::*;\n// v1\ncomponent!(Drift);\n"
CARD = {
    "title": "Slow drift",
    "description": "Fires when the level creeps.",
    "role": "rule",
    "category": "drift",
    "version": "0.1.0",
    "inputs": [
        {"name": "x", "description": "", "type": "value", "shape": "per-feature"}
    ],
    "outputs": [
        {
            "name": "level",
            "description": "",
            "type": "features",
            "shape": "per-feature",
        },
        {"name": "fired", "description": "", "type": "event", "shape": "per-feature"},
    ],
    "settings": [],
    "learns": False,
}


class FakeSandbox(Sandbox):
    """Builds every source whose text does not say `broken`; replays by rule."""

    def __init__(self):
        super().__init__(ComponentSettings())
        self.replays: list[dict[str, Any]] = []
        self.fail_at: int | None = None

    async def build(self, source: str, version: str) -> Built:
        if "broken" in source:
            return Built(False, "src/lib.rs:2:1: error: expected item", 0.2)
        return Built(
            True, "", 0.4, b"\0asm-" + source.encode(), CARD | {"version": version}
        )

    async def replay(self, wasm, csv, settings, fuel) -> Ran:
        rows = [line.split(",") for line in csv.splitlines()[1:]]
        self.replays.append({"rows": len(rows), "settings": settings})
        ran = Ran(seconds=0.05)
        for index, (time, value, *_) in enumerate(rows):
            if self.fail_at is not None and index == self.fail_at:
                ran.failure = (
                    f"at tick {index} (time {time}): the component failed: "
                    "<script>alert(1)</script>"
                )
                break
            fired = (
                {"reason": "level crept up", "strength": 2.5}
                if float(value) > 40
                else None
            )
            ran.lines.append(
                {
                    "time": int(time),
                    "outputs": {"level": float(value), "fired": fired},
                    "fuel": 1000 + index,
                }
            )
        return ran


@pytest_asyncio.fixture
async def library(member_database, monkeypatch):
    set_auth_env(monkeypatch)
    engine, sessions = member_database
    async with engine.begin() as connection:
        for table in (
            Agent,
            AgentOwner,
            HostedAgent,
            DesignConversation,
            DesignMessage,
            LibraryComponent,
            ComponentReplay,
            ComponentPromotion,
            ComponentPolicyRule,
        ):
            await connection.run_sync(table.__table__.create)
        await connection.run_sync(Telemetry.__table__.to_metadata(MetaData()).create)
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
                role=role,
                is_active=True,
                is_verified=True,
                session_version=0,
            )
            for index, role in ((1, "user"), (2, "admin"))
        ]
        session.add_all(members)
        session.add_all(
            [
                Agent(
                    id=10,
                    name="Claude Code",
                    key_hash=agent_key_digest(KEY),
                    key_hint="abcd",
                ),
                Agent(
                    id=11,
                    name="Other",
                    key_hash=agent_key_digest(OTHER_KEY),
                    key_hint="efgh",
                ),
            ]
        )
        now = datetime.now(UTC)
        session.add_all(
            Telemetry(
                reading_id="oven/temperature",
                timestamp=now - timedelta(minutes=100 - minute),
                value=30.0 + minute / 5,
            )
            for minute in range(100)
        )
        await session.commit()
    app = gateway_app(sessions=sessions)
    sandbox = FakeSandbox()

    async def with_sandbox():
        async with sessions() as session:
            yield ComponentLibrary(session, sandbox)
            await session.commit()

    app.dependency_overrides[get_component_library] = with_sandbox
    headers = {
        "member": {"Authorization": f"Bearer {access_token(members[0])}"},
        "admin": {"Authorization": f"Bearer {access_token(members[1])}"},
        "key": {"Authorization": f"Bearer {KEY}"},
        "other key": {"Authorization": f"Bearer {OTHER_KEY}"},
    }
    return SimpleNamespace(app=app, sessions=sessions, headers=headers, sandbox=sandbox)


async def write(client, by, source=SOURCE, name="slow-drift", **extra):
    return await client.post(
        PATH, json={"name": name, "source": source, **extra}, headers=by
    )


async def test_a_draft_is_content_addressed_and_never_edited(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        first = await write(client, by["key"])
        assert first.status_code == 201
        body = first.json()
        assert body["id"] == content_id("slow-drift", SOURCE)
        assert (body["version"], body["stage"], body["build_state"]) == (
            1,
            "draft",
            "unbuilt",
        )
        assert (body["written_by"], body["author_name"]) == ("agent", "Claude Code")

        again = await write(client, by["key"])
        assert again.status_code == 200 and again.json()["id"] == body["id"]

        changed = SOURCE.replace("v1", "v2")
        taken = await write(client, by["key"], changed)
        assert taken.status_code == 409
        assert body["id"] in taken.json()["detail"]

        second = await write(client, by["key"], changed, parent_id=body["id"])
        assert second.status_code == 201
        assert (
            second.json()["version"] == 2 and second.json()["parent_id"] == body["id"]
        )
        assert "-// v1\n+// v2" in second.json()["diff"]
        assert [item["version"] for item in second.json()["versions"]] == [1, 2]

        stale = await write(
            client, by["key"], SOURCE.replace("v1", "v3"), parent_id=body["id"]
        )
        assert stale.status_code == 409

        refused = await write(
            client, by["key"], SOURCE + 'const X: &str = include_str!("/etc/passwd");'
        )
        assert refused.status_code == 422
        assert "include_str" in refused.json()["detail"]


async def test_another_key_sees_no_draft_but_members_see_all(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        draft = (await write(client, by["key"])).json()
        hidden = await client.get(f"{PATH}/{draft['id']}", headers=by["other key"])
        assert hidden.status_code == 404
        assert (await client.get(PATH, headers=by["other key"])).json() == []
        seen = await client.get(f"{PATH}/{draft['id']}", headers=by["member"])
        assert seen.status_code == 200 and seen.json()["source"] == SOURCE
        assert [
            item["id"] for item in (await client.get(PATH, headers=by["member"])).json()
        ] == [draft["id"]]


async def test_another_key_can_neither_follow_nor_read_a_draft_through_its_name(
    library,
):
    by = library.headers
    async with asgi_client(library.app) as client:
        draft = (await write(client, by["key"])).json()
        taken = await write(client, by["other key"], SOURCE.replace("v1", "v2"))
        assert taken.status_code == 409 and draft["id"] not in taken.json()["detail"]
        follow = await write(
            client, by["other key"], SOURCE.replace("v1", "v2"), parent_id=draft["id"]
        )
        assert follow.status_code == 409
        same = await write(client, by["other key"])
        assert same.status_code == 409


async def test_a_build_keeps_the_card_and_a_failed_one_its_log(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        draft = (await write(client, by["key"])).json()
        built = await client.post(f"{PATH}/{draft['id']}/build", headers=by["key"])
        assert built.status_code == 200
        assert built.json()["build_state"] == "built"
        assert built.json()["card"]["title"] == "Slow drift"
        assert built.json()["wasm_digest"].startswith("sha256:")
        read = (await client.get(f"{PATH}/{draft['id']}", headers=by["key"])).json()
        assert (read["title"], read["role"]) == ("Slow drift", "rule")

        broken = (
            await write(client, by["key"], SOURCE + "// broken", name="broken-one")
        ).json()
        failed = await client.post(f"{PATH}/{broken['id']}/build", headers=by["key"])
        assert failed.json()["build_state"] == "failed"
        assert "expected item" in failed.json()["build_log"]
        replay = await client.post(
            f"{PATH}/{broken['id']}/replays",
            json={"reading_id": "oven/temperature"},
            headers=by["key"],
        )
        assert replay.status_code == 422 and "does not build" in replay.json()["detail"]


async def test_a_passing_replay_makes_the_draft_tested_and_is_recorded(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        draft = (await write(client, by["key"])).json()
        replay = await client.post(
            f"{PATH}/{draft['id']}/replays",
            json={"reading_id": "oven/temperature", "days": 1, "settings": {"size": 5}},
            headers=by["key"],
        )
        assert replay.status_code == 201, replay.text
        body = replay.json()
        assert (body["ticks"], body["passed"], body["failure"]) == (100, True, None)
        assert body["bindings"] == {"x": "oven/temperature"}
        assert library.sandbox.replays == [{"rows": 100, "settings": {"size": 5}}]
        summary = body["summary"]
        assert summary["fired_count"] == 49
        assert summary["fired"][0]["reason"] == "level crept up"
        assert (
            summary["fuel"]["max"] == 1099 and summary["fuel"]["budget"] == 10_000_000
        )
        assert summary["inputs"]["x"][0][1] == 30.0
        assert "level" in summary["outputs"] and "fired" not in summary["outputs"]

        read = (await client.get(f"{PATH}/{draft['id']}", headers=by["member"])).json()
        assert read["stage"] == "tested"
        assert read["replays"][0]["id"] == body["id"]
        [promotion] = read["promotions"]
        assert promotion | {"created_at": None, "decided_at": None, "id": None} == {
            "id": None,
            "component_id": draft["id"],
            "from_stage": "draft",
            "to_stage": "tested",
            "target": None,
            "level": "replay",
            "state": "approved",
            "requested_by": "Claude Code",
            "decided_by": "replay",
            "replay_id": body["id"],
            "note": "Ran all 100 ticks without a failure.",
            "stub": None,
            "created_at": None,
            "decided_at": None,
        }
        again = await client.get(
            f"{PATH}/{draft['id']}/replays/{body['id']}", headers=by["member"]
        )
        assert again.json() == body


async def test_a_failed_replay_keeps_the_draft_and_says_where(library):
    by = library.headers
    library.sandbox.fail_at = 7
    async with asgi_client(library.app) as client:
        draft = (await write(client, by["key"])).json()
        replay = (
            await client.post(
                f"{PATH}/{draft['id']}/replays",
                json={"reading_id": "oven/temperature"},
                headers=by["key"],
            )
        ).json()
        assert (replay["ticks"], replay["passed"]) == (7, False)
        assert replay["failure"]["tick"] == 7
        assert replay["failure"]["reason"].endswith("<script>alert(1)</script>")
        read = (await client.get(f"{PATH}/{draft['id']}", headers=by["key"])).json()
        assert read["stage"] == "draft" and read["promotions"] == []
        review = await client.post(
            f"{PATH}/{draft['id']}/reviews",
            json={"target": "shadow"},
            headers=by["key"],
        )
        assert (
            review.status_code == 422 and "Replay it first" in review.json()["detail"]
        )


async def test_a_replay_needs_recorded_values_of_each_input(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        draft = (await write(client, by["key"])).json()
        none = await client.post(
            f"{PATH}/{draft['id']}/replays",
            json={"reading_id": "pump/unknown"},
            headers=by["key"],
        )
        assert (
            none.status_code == 422 and "no recorded numbers" in none.json()["detail"]
        )
        wrong = await client.post(
            f"{PATH}/{draft['id']}/replays",
            json={"bindings": {"y": "oven/temperature"}},
            headers=by["key"],
        )
        assert (
            wrong.status_code == 422
            and "exactly the inputs x" in wrong.json()["detail"]
        )


async def passing_version(client, by, name="slow-drift"):
    draft = (await write(client, by["key"], name=name)).json()
    await client.post(
        f"{PATH}/{draft['id']}/replays",
        json={"reading_id": "oven/temperature"},
        headers=by["key"],
    )
    return draft["id"]


async def test_by_default_a_member_decides_each_review(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        component = await passing_version(client, by)
        asked = await client.post(
            f"{PATH}/{component}/reviews",
            json={"target": "live", "note": "Caught the drift."},
            headers=by["key"],
        )
        assert asked.status_code == 201
        assert asked.json() | {"created_at": None, "id": None} == {
            "id": None,
            "component_id": component,
            "from_stage": "tested",
            "to_stage": "reviewed",
            "target": "live",
            "level": "ask",
            "state": "waiting",
            "requested_by": "Claude Code",
            "decided_by": None,
            "replay_id": asked.json()["replay_id"],
            "note": "Caught the drift.",
            "stub": None,
            "created_at": None,
            "decided_at": None,
        }
        assert asked.json()["replay_id"] is not None
        twice = await client.post(
            f"{PATH}/{component}/reviews", json={"target": "live"}, headers=by["key"]
        )
        assert twice.json()["id"] == asked.json()["id"]

        decision = f"{PATH}/{component}/reviews/{asked.json()['id']}"
        refused = await client.post(
            decision, json={"decision": "approve"}, headers=by["key"]
        )
        assert refused.status_code == 403
        approved = await client.post(
            decision,
            json={"decision": "approve", "note": "Looks right."},
            headers=by["member"],
        )
        assert approved.json()["state"] == "approved"
        assert approved.json()["decided_by"] == "m1@example.test"
        assert approved.json()["note"] == "Caught the drift.\n\nLooks right."
        assert "graph host" in approved.json()["stub"]
        again = await client.post(
            decision, json={"decision": "decline"}, headers=by["member"]
        )
        assert again.status_code == 409
        read = (await client.get(f"{PATH}/{component}", headers=by["member"])).json()
        assert read["stage"] == "reviewed" and read["reviewed_for"] == ["live"]
        assert [(item["to_stage"], item["state"]) for item in read["promotions"]] == [
            ("tested", "approved"),
            ("reviewed", "approved"),
        ]


async def test_the_policy_is_set_per_target_role_and_agent_key(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        rules = {
            "rules": [
                {"target": "shadow", "level": "reviewer"},
                {
                    "target": "shadow",
                    "role": "rule",
                    "agent_id": 10,
                    "level": "automatic",
                },
                {"target": "live", "role": "transform", "level": "automatic"},
            ]
        }
        refused = await client.put(
            "/v1/component-policy", json=rules, headers=by["member"]
        )
        assert refused.status_code == 403
        assert (
            await client.put("/v1/component-policy", json=rules, headers=by["key"])
        ).status_code == 403
        saved = await client.put(
            "/v1/component-policy", json=rules, headers=by["admin"]
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["default"] == "ask" and len(saved.json()["rules"]) == 3
        read = await client.get("/v1/component-policy", headers=by["key"])
        assert read.json() == saved.json()

        trusted = await passing_version(client, by)
        shadow = (
            await client.post(
                f"{PATH}/{trusted}/reviews",
                json={"target": "shadow"},
                headers=by["key"],
            )
        ).json()
        assert (shadow["level"], shadow["state"], shadow["decided_by"]) == (
            "automatic",
            "approved",
            "policy: automatic",
        )
        live = (
            await client.post(
                f"{PATH}/{trusted}/reviews", json={"target": "live"}, headers=by["key"]
            )
        ).json()
        assert (live["level"], live["state"]) == ("ask", "waiting")
        read = (await client.get(f"{PATH}/{trusted}", headers=by["key"])).json()
        assert read["stage"] == "reviewed"

    async with asgi_client(library.app) as client:
        fresh = await passing_version(client, by, name="other-drift")
    async with library.sessions() as session:
        row = await session.get(LibraryComponent, fresh)
        row.agent_id = 11
        await session.commit()
    async with asgi_client(library.app) as client:
        reviewer = (
            await client.post(
                f"{PATH}/{fresh}/reviews",
                json={"target": "shadow"},
                headers=by["member"],
            )
        ).json()
        assert (reviewer["level"], reviewer["state"]) == ("reviewer", "waiting")
        assert "No reviewer agent runs yet" in reviewer["stub"]

        duplicate = await client.put(
            "/v1/component-policy",
            json={
                "rules": [
                    {"target": "live", "level": "ask"},
                    {"target": "live", "level": "automatic"},
                ]
            },
            headers=by["admin"],
        )
        assert duplicate.status_code == 422
        unknown = await client.put(
            "/v1/component-policy",
            json={"rules": [{"target": "live", "agent_id": 99, "level": "automatic"}]},
            headers=by["admin"],
        )
        assert unknown.status_code == 422


async def test_a_draft_names_the_chat_it_came_from(library):
    by = library.headers
    async with library.sessions() as session:
        session.add(
            DesignConversation(
                id="chat-1", title="Oven", member_id=1, agent_id=10, state="idle"
            )
        )
        session.add(
            DesignConversation(
                id="chat-2", title="Other", member_id=2, agent_id=11, state="idle"
            )
        )
        await session.commit()
    async with asgi_client(library.app) as client:
        written = await write(client, by["key"], conversation_id="chat-1")
        assert written.json()["conversation_id"] == "chat-1"
        foreign = await write(
            client, by["key"], SOURCE + "// x", name="x-drift", conversation_id="chat-2"
        )
        assert foreign.status_code == 422


async def test_a_member_does_not_decide_their_own_request(library):
    by = library.headers
    async with asgi_client(library.app) as client:
        component = await passing_version(client, by)
        asked = await client.post(
            f"{PATH}/{component}/reviews",
            json={"target": "shadow"},
            headers=by["member"],
        )
        own = await client.post(
            f"{PATH}/{component}/reviews/{asked.json()['id']}",
            json={"decision": "approve"},
            headers=by["member"],
        )
        assert own.status_code == 422 and "another member" in own.json()["detail"]
        other = await client.post(
            f"{PATH}/{component}/reviews/{asked.json()['id']}",
            json={"decision": "approve"},
            headers=by["admin"],
        )
        assert other.json()["state"] == "approved"


async def test_a_reply_shows_only_versions_its_key_may_read(library):
    by = library.headers
    async with library.sessions() as session:
        session.add_all(
            [
                DesignConversation(
                    id="mine", title="Oven", member_id=1, agent_id=10, state="idle"
                ),
                DesignConversation(
                    id="theirs", title="Oven", member_id=1, agent_id=11, state="idle"
                ),
            ]
        )
        await session.commit()

    def post(conversation, *parts, who="key"):
        return client.post(
            f"/v1/conversations/{conversation}/messages",
            json={"parts": [{"type": "text", "text": "Here."}, *parts]},
            headers=by[who],
        )

    async with asgi_client(library.app) as client:
        draft = (await write(client, by["key"])).json()
        other = (await write(client, by["key"], SOURCE + "// b", name="b-drift")).json()
        replay = (
            await client.post(
                f"{PATH}/{draft['id']}/replays",
                json={
                    "reading_id": "oven/temperature",
                    "days": 1,
                    "settings": {"size": 5},
                },
                headers=by["key"],
            )
        ).json()
        card = {"type": "component", "component_id": other["id"]}
        shown = {
            "type": "replay",
            "component_id": draft["id"],
            "replay_id": replay["id"],
        }
        assert (await post("mine", card, shown)).status_code == 201
        assert (await post("theirs", card, who="other key")).status_code == 422
        mixed = shown | {"component_id": other["id"]}
        assert (await post("mine", mixed)).status_code == 422
        assert (await post("mine", card, who="member")).status_code == 422
        tested = {"type": "component", "component_id": draft["id"]}
        assert (await post("theirs", tested, who="other key")).status_code == 201


async def test_the_tick_limit_is_shared_by_every_input_before_loading(
    library, monkeypatch
):
    from off_key_core.config.components import get_component_settings

    monkeypatch.setenv("COMPONENT_REPLAY_TICKS", "40")
    get_component_settings.cache_clear()
    monkeypatch.setitem(
        CARD,
        "inputs",
        [
            {"name": port, "description": "", "type": "value", "shape": "per-feature"}
            for port in ("x", "y")
        ],
    )
    by = library.headers
    try:
        async with asgi_client(library.app) as client:
            draft = (await write(client, by["key"])).json()
            replay = await client.post(
                f"{PATH}/{draft['id']}/replays",
                json={
                    "bindings": {"x": "oven/temperature", "y": "oven/temperature"},
                    "days": 1,
                },
                headers=by["key"],
            )
    finally:
        get_component_settings.cache_clear()
    assert replay.status_code == 201, replay.text
    assert replay.json()["ticks"] == library.sandbox.replays[-1]["rows"] == 20
