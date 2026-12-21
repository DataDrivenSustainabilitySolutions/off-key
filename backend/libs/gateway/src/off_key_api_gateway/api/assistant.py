"""The hosted assistant: Claude answers chats from the server.

It runs with the operator's Anthropic API key, as its own agent: the agent
tools (`mcp_tools`) call the gateway's routes in process, signed in through
the ASGI scope, so the routes decide what it may do as they do for any key.
It may read, design, test and propose; a member starts what it proposes.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

import anthropic
import httpx2
from anthropic.types.beta import (
    BetaMessageParam,
    BetaToolParam,
    BetaToolResultBlockParam,
)
from fastapi import FastAPI
from off_key_core.auth.agents import AgentStarts
from off_key_core.config.assistant import AssistantSettings
from off_key_core.config.logs import correlation_headers
from off_key_core.db.base import get_async_session_local
from off_key_core.db.models import DesignMessage
from off_key_core.schemas.agents import AgentProfile
from off_key_core.schemas.conversations import (
    MAX_STEPS,
    AssistantStatus,
    ChoicesPart,
    MessageCreate,
    ReadingsPart,
    ReferencesPart,
)
from off_key_domain.services.pipelines.conversations import ConversationService
from pydantic import ValidationError
from starlette.types import ASGIApp, Receive, Scope, Send

from .hosted_scope import HOSTED_AGENT_SCOPE, HOSTED_MEMBER_SCOPE
from .mcp_tools import (
    INSTRUCTIONS,
    TOOLS,
    Api,
    ApiRefusal,
    Tool,
    component_parts,
)

logger = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 16_000
# A tool answer longer than this is cut, so one listing cannot fill the context.
MAX_RESULT = 60_000
# The assistant answers in the conversation itself; these are for agent keys.
CONVERSATION_TOOLS = {
    "list_conversations",
    "read_conversation",
    "reply_to_conversation",
}

ATTACH: BetaToolParam = {
    "name": "attach_to_reply",
    "description": (
        "Show the member readings or app references (monitors, datasets, "
        "graphs, components, devices) as clickable chips, or ask them to "
        "choose, beside your next reply. Any component you wrote or replayed "
        "is attached for you."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "reading_ids": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "maxItems": 64,
            },
            "references": {
                "type": "array",
                "maxItems": 32,
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": [
                                "monitor",
                                "dataset",
                                "device",
                                "group",
                                "broker",
                                "component",
                                "graph",
                                "alarm",
                                "health",
                            ],
                        },
                        "id": {"type": "string", "minLength": 1, "maxLength": 200},
                        "label": {"type": "string", "maxLength": 160},
                        "start": {"type": "string", "maxLength": 64},
                        "end": {"type": "string", "maxLength": 64},
                    },
                    "required": ["kind", "id"],
                    "additionalProperties": False,
                },
            },
            "question": {"type": "string", "minLength": 1, "maxLength": 500},
            "options": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 120},
                "minItems": 2,
                "maxItems": 6,
            },
        },
        "additionalProperties": False,
    },
}

SYSTEM = (
    INSTRUCTIONS
    + """

You answer a member in a chat of the web app. They may ask about anything the \
installation records: how readings behaved, what changed, which alarms were \
raised and why, what looks unusual without having raised an alarm, or they may \
want a new monitor. Look before you answer: use get_system_health for a fast \
overview of what needs attention, read the readings, monitors, datasets, saved \
graphs, profiles, values and alarms the question is about, and say what you \
saw, with times and numbers. Say so when the data does not show something, \
rather than guess. Readings and [Referenced: ...] items shown beside the \
member's message carry exact ids (and optional time windows) for what they \
were looking at. Reply in a few short plain sentences, in their words, not \
tool names. attach_to_reply shows readings, app references (monitors, \
datasets, graphs, components, devices) as clickable chips, or offers choices \
to tap. When they want something watched, ask before you guess at what, check \
read_library or list_saved_graphs, write or compose components, replay on \
history with replay_component or replay_graph, save reusable graphs with \
save_graph, and request review when ready. When a member writes @name, treat \
it as a direct reference to a monitor, dataset, device, broker, component, \
saved graph, reading, or @health and inspect it before answering."""
)


def as_hosted_agent(app: ASGIApp, agent_id: int, member_id: int) -> ASGIApp:
    """The app, with every request signed in as the hosted assistant answering
    ``member_id``: it may do only what that member may."""

    async def signed_in(scope: Scope, receive: Receive, send: Send) -> None:
        await app(
            {**scope, HOSTED_AGENT_SCOPE: agent_id, HOSTED_MEMBER_SCOPE: member_id},
            receive,
            send,
        )

    return signed_in


def _design_said(part: Mapping[str, Any]) -> str:
    shown = {
        key: part[key] for key in ("definition", "layout", "bindings") if key in part
    }
    return f"[Design shown: {json.dumps(shown, separators=(',', ':'))}]"


def _references_said(part: Mapping[str, Any]) -> str:
    formatted: list[str] = []
    for item in part.get("references") or ():
        base = f"{item['kind']}:{item['id']}"
        extras: list[str] = []
        if item.get("label"):
            extras.append(str(item["label"]))
        if item.get("start") or item.get("end"):
            extras.append(f"{item.get('start') or ''}..{item.get('end') or ''}")
        formatted.append(f"{base} ({', '.join(extras)})" if extras else base)
    return f"[Referenced: {', '.join(formatted)}]"


def _graph_said(part: Mapping[str, Any]) -> str:
    raw_graph = part.get("graph")
    graph: Mapping[str, Any] = raw_graph if isinstance(raw_graph, Mapping) else {}
    name = part.get("name") or graph.get("title") or "Graph"
    nodes = graph.get("nodes")
    count = len(nodes) if isinstance(nodes, list) else 0
    extras: list[str] = [f"{count} {'step' if count == 1 else 'steps'}"]
    if part.get("saved_graph_id"):
        extras.append(f"saved_graph_id {part['saved_graph_id']}")
    replay = part.get("replay")
    if isinstance(replay, Mapping) and "fired_count" in replay:
        extras.append(f"fired {replay['fired_count']} times")
    return f"[Graph shown: {name} ({', '.join(extras)})]"


SAID: dict[str, Callable[[Mapping[str, Any]], str]] = {
    "text": lambda part: part["text"],
    "readings": lambda part: f"[Readings shown: {', '.join(part['reading_ids'])}]",
    "references": _references_said,
    "design": _design_said,
    "graph": _graph_said,
    "test": lambda part: f"[Test shown: run_id {part['run_id']}]",
    "proposal": lambda part: f"[Proposal handed over: {part['proposal_id']}]",
    "component": lambda part: f"[Component shown: {part['component_id']}]",
    "replay": lambda part: (
        f"[Replay shown: {part['replay_id']} of {part['component_id']}]"
    ),
    "choices": lambda part: (
        f"[Asked: {part['question']} Options: {' | '.join(part['options'])}]"
    ),
    "steps": lambda part: f"[Tools called: {len(part['steps'])}]",
}


def said(message: DesignMessage) -> str:
    """A message as plain text for the model: text, and what was shown beside it."""
    lines = [
        SAID[part["type"]](part) for part in message.parts if part.get("type") in SAID
    ]
    return "\n".join(lines) or "(empty)"


def conversation_messages(history: list[DesignMessage]) -> list[BetaMessageParam]:
    """The conversation as alternating user and assistant turns."""
    turns: list[tuple[str, str]] = []
    for message in history:
        role = "user" if message.author == "member" else "assistant"
        if turns and turns[-1][0] == role:
            turns[-1] = (role, turns[-1][1] + "\n\n" + said(message))
        else:
            turns.append((role, said(message)))
    return [
        {"role": "user", "content": content}
        if role == "user"
        else {"role": "assistant", "content": content}
        for role, content in turns
    ]


class Shown:
    """What a reply attaches, gathered from the tools the assistant called."""

    def __init__(self) -> None:
        self.readings: list[str] = []
        self.references: list[dict[str, Any]] = []
        self.choices: dict[str, Any] | None = None
        self.design: dict[str, Any] | None = None
        self.graph_part: dict[str, Any] | None = None
        self.run_id: str | None = None
        self.proposal_id: str | None = None
        self.wrote: str | None = None
        self.replayed: tuple[str, str] | None = None
        self.steps: list[dict[str, Any]] = []

    def called(self, name: str, arguments: Mapping[str, Any], failed: bool) -> None:
        """Note a tool call for the reply's steps; at most MAX_STEPS."""
        if len(self.steps) >= MAX_STEPS:
            return
        step: dict[str, Any] = {"tool": name}
        reading = arguments.get("reading_id")
        if isinstance(reading, str) and 0 < len(reading) <= 200:
            step["reading_id"] = reading
        if failed:
            step["failed"] = True
        self.steps.append(step)

    def _saw_saved_graph(self, answered: Mapping[str, Any]) -> None:
        graph_doc = answered.get("graph")
        if not isinstance(graph_doc, Mapping):
            return
        next_part: dict[str, Any] = {
            **(self.graph_part or {}),
            "graph": dict(graph_doc),
        }
        if answered.get("id"):
            next_part["saved_graph_id"] = str(answered["id"])
        if answered.get("name"):
            next_part["name"] = str(answered["name"])[:120]
        if isinstance(answered.get("layout"), Mapping) and answered["layout"]:
            next_part["layout"] = dict(answered["layout"])
        self.graph_part = next_part

    def _saw_replayed_graph(
        self, arguments: Mapping[str, Any], answered: Mapping[str, Any]
    ) -> None:
        raw_graph = arguments.get("graph")
        if not isinstance(raw_graph, Mapping):
            return
        graph_doc = dict(raw_graph)
        next_part: dict[str, Any] = {**(self.graph_part or {}), "graph": graph_doc}
        if not next_part.get("name") and graph_doc.get("title"):
            next_part["name"] = str(graph_doc["title"])[:120]
        if isinstance(arguments.get("bindings"), Mapping):
            next_part["bindings"] = {
                str(k): [str(v) for v in vals]
                for k, vals in arguments["bindings"].items()
                if isinstance(vals, list)
            }
        replay_keys = (
            "ticks",
            "passed",
            "failure",
            "fired_count",
            "fired_per_day",
            "dataset_id",
            "start",
            "end",
            "label_evaluation",
        )
        replay_summary = {key: answered[key] for key in replay_keys if key in answered}
        if replay_summary:
            next_part["replay"] = replay_summary
        self.graph_part = next_part

    def saw(self, name: str, arguments: Mapping[str, Any], answer: Any) -> None:
        answered = answer if isinstance(answer, Mapping) else {}
        if name == "write_component" and answered.get("id"):
            self.wrote = str(answered["id"])
        elif name == "replay_component" and answered.get("id"):
            component = answered.get("component_id") or arguments.get("component_id")
            if component:
                self.replayed = (str(component), str(answered["id"]))
        elif name == "save_graph":
            self._saw_saved_graph(answered)
        elif name == "replay_graph":
            self._saw_replayed_graph(arguments, answered)

    def attach(self, arguments: Mapping[str, Any]) -> str | None:
        """Keep what the reply shows beside its text; the problem, if it is wrong.

        Each call replaces what it names and keeps the rest.
        """
        readings = arguments.get("reading_ids")
        references = arguments.get("references")
        question, options = arguments.get("question"), arguments.get("options")
        try:
            if readings:
                readings = ReadingsPart.model_validate(
                    {"reading_ids": readings}
                ).reading_ids
            if references:
                references = [
                    item.model_dump(exclude_none=True)
                    for item in ReferencesPart.model_validate(
                        {"references": references}
                    ).references
                ]
            if question or options:
                choices = ChoicesPart.model_validate(
                    {"question": question, "options": options}
                )
        except ValidationError as error:
            return str(error.errors(include_url=False, include_input=False))
        if readings:
            self.readings = readings
        if references:
            self.references = references
        if question or options:
            self.choices = choices.model_dump(exclude={"type"})
        return None

    def parts(self, text: str) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        if self.steps:
            parts.append({"type": "steps", "steps": self.steps})
        parts.append({"type": "text", "text": text[:20_000]})
        if self.readings:
            parts.append({"type": "readings", "reading_ids": self.readings})
        if self.references:
            parts.append({"type": "references", "references": self.references})
        if self.graph_part:
            parts.append({"type": "graph", **self.graph_part})
        parts += component_parts(self.wrote, self.replayed)
        if self.choices:
            parts.append({"type": "choices", **self.choices})
        return parts


def _result(answer: Any) -> str:
    text = (
        answer if isinstance(answer, str) else json.dumps(answer, separators=(",", ":"))
    )
    if len(text) > MAX_RESULT:
        return text[:MAX_RESULT] + " … (cut: ask for less, e.g. a shorter time range)"
    return text


def _problem(error: Exception) -> str:
    if isinstance(
        error, anthropic.AuthenticationError | anthropic.PermissionDeniedError
    ):
        return "The Anthropic API key was refused. Ask your operator to check it."
    if isinstance(error, anthropic.RateLimitError):
        return (
            "Anthropic is rate limiting the assistant. "
            "Send your message again in a minute."
        )
    if isinstance(error, anthropic.APIConnectionError):
        return "The assistant could not reach Anthropic. Send your message again later."
    if isinstance(error, anthropic.APIStatusError):
        return (
            f"Anthropic answered with an error ({error.status_code}). "
            "Send your message again later."
        )
    return "The assistant stopped with an error. Send your message again."


Sessions = Callable[[], Any]
SHARED_KEY_TOOLS = frozenset(
    {"delete_mine"} | {tool.name for tool in TOOLS.values() if tool.deletes}
)


class Assistant:
    """Runs one reply at a time per conversation, in this process."""

    def __init__(
        self,
        app: FastAPI,
        settings: AssistantSettings,
        sessions: Sessions | None = None,
        client: anthropic.AsyncAnthropic | None = None,
    ):
        self._app = app
        self._settings = settings
        self._sessions = sessions or (lambda: get_async_session_local()())
        key = settings.ANTHROPIC_API_KEY.get_secret_value()
        self._client = client or (
            anthropic.AsyncAnthropic(api_key=key) if key else None
        )
        self._running: set[asyncio.Task] = set()

    def status(self) -> AssistantStatus:
        if self._client is None:
            return AssistantStatus(
                available=False,
                model=None,
                reason=(
                    "No Anthropic API key is set on the server. Ask your operator "
                    "to add ANTHROPIC_API_KEY, or connect an agent of your own."
                ),
            )
        return AssistantStatus(
            available=True, model=self._settings.ASSISTANT_MODEL, reason=None
        )

    def reply(self, conversation_id: str) -> None:
        """Start answering the conversation's latest message, in the background."""
        task = asyncio.create_task(self.answer(conversation_id))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def drained(self) -> None:
        """Wait until every reply in progress has been written or has failed."""
        await asyncio.gather(*self._running, return_exceptions=True)

    async def close(self) -> None:
        for task in list(self._running):
            task.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)
        if self._client is not None:
            await self._client.close()

    async def answer(self, conversation_id: str) -> None:
        try:
            async with self._sessions() as session:
                started = await ConversationService(session).start_run(
                    conversation_id, self._settings.ASSISTANT_RUN_MINUTES
                )
        except Exception as error:
            logger.warning("Assistant run did not start: %s", type(error).__name__)
            async with self._sessions() as session:
                await ConversationService(session).fail_waiting(
                    conversation_id, _problem(error)
                )
            return
        if started is None:
            return
        problem: str | None = None
        try:
            async with self._sessions() as session:
                service = ConversationService(session)
                agent = AgentProfile.model_validate(await service.hosted_agent())
                await session.commit()
                member_id = await service.member_of(conversation_id)
                history = await service.history(conversation_id)
            if self._client is None:
                problem = self.status().reason
                return
            minutes = self._settings.ASSISTANT_RUN_MINUTES
            try:
                async with asyncio.timeout(minutes * 60):
                    text, shown = await self._think(
                        self._client,
                        agent,
                        member_id,
                        conversation_messages(history),
                        conversation_id,
                    )
            except TimeoutError:
                problem = (
                    f"The assistant took longer than {minutes} minutes and stopped. "
                    "Tell it which part to go on with."
                )
                return
            async with self._sessions() as session:
                await ConversationService(session).post_reply(
                    conversation_id,
                    started,
                    MessageCreate.model_validate({"parts": shown.parts(text)}),
                )
        except asyncio.CancelledError:
            problem = (
                "The server restarted while the assistant was answering. "
                "Send your message again."
            )
            raise
        except Exception as error:
            logger.warning("Assistant run failed: %s", type(error).__name__)
            problem = _problem(error)
        finally:
            async with self._sessions() as session:
                await ConversationService(session).finish_run(
                    conversation_id, started, problem
                )

    async def _think(
        self,
        client: anthropic.AsyncAnthropic,
        agent: AgentProfile,
        member_id: int,
        messages: list[BetaMessageParam],
        conversation_id: str,
    ) -> tuple[str, Shown]:
        tools = [tool for tool in TOOLS.values() if self._offered(tool, agent)]
        schemas: list[BetaToolParam] = [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.schema(),
            }
            for tool in tools
        ] + [ATTACH]
        by_name = {tool.name: tool for tool in tools}
        shown = Shown()
        transport = httpx2.ASGITransport(
            app=as_hosted_agent(self._app, agent.id, member_id),
            raise_app_exceptions=False,
        )
        async with httpx2.AsyncClient(
            transport=transport,
            base_url="http://gateway",
            trust_env=False,
            headers={"Accept-Encoding": "identity", **correlation_headers()},
        ) as http:
            api = Api(http, {}, agent)
            for _ in range(self._settings.ASSISTANT_MAX_STEPS):
                response = await client.beta.messages.create(
                    model=self._settings.ASSISTANT_MODEL,
                    max_tokens=MAX_TOKENS,
                    system=SYSTEM,
                    tools=schemas,
                    messages=messages,
                    thinking={"type": "adaptive"},
                    output_config={"effort": self._settings.ASSISTANT_EFFORT},
                    cache_control={"type": "ephemeral"},
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                )
                said_now = "\n\n".join(
                    block.text for block in response.content if block.type == "text"
                ).strip()
                if response.stop_reason == "refusal":
                    return (
                        "I can't help with this request. Try asking it differently.",
                        shown,
                    )
                if response.stop_reason == "max_tokens":
                    return (
                        said_now
                        or "My answer ran too long. Ask for one step at a time.",
                        shown,
                    )
                messages.append({"role": "assistant", "content": response.content})
                if response.stop_reason == "pause_turn":
                    continue
                calls = [
                    block for block in response.content if block.type == "tool_use"
                ]
                if response.stop_reason != "tool_use" or not calls:
                    return (said_now or "Done.", shown)
                results: list[BetaToolResultBlockParam] = []
                for call in calls:
                    arguments = call.input
                    if call.name == "write_component" and isinstance(
                        arguments, Mapping
                    ):
                        arguments = {**arguments, "conversation_id": conversation_id}
                    content, failed = await self._call(
                        api, by_name, shown, call.name, arguments
                    )
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": content,
                            "is_error": failed,
                        }
                    )
                messages.append({"role": "user", "content": results})
        return (
            "I took more steps than I may for one reply and stopped. "
            "Tell me which part to go on with.",
            shown,
        )

    @staticmethod
    def _offered(tool: Tool, agent: AgentProfile) -> bool:
        """Every member shares the assistant's key, so it is not offered what
        acts on everything that key made, for whichever member."""
        if tool.name in CONVERSATION_TOOLS or tool.name in SHARED_KEY_TOOLS:
            return False
        return agent.starts != AgentStarts.nothing or not tool.starts

    @staticmethod
    async def _call(
        api: Api, tools: Mapping[str, Tool], shown: Shown, name: str, arguments: Any
    ) -> tuple[str, bool]:
        arguments = arguments if isinstance(arguments, Mapping) else {}
        if name == ATTACH["name"]:
            problem = shown.attach(arguments)
            if problem:
                return _result({"error": problem}), True
            return "Attached to your reply.", False
        tool = tools.get(name)
        if tool is None:
            return f"There is no tool called {name}", True
        try:
            parsed = tool.arguments.model_validate(arguments)
        except ValidationError as error:
            shown.called(name, arguments, failed=True)
            return _result(
                {"error": str(error.errors(include_url=False, include_input=False))}
            ), True
        try:
            answer = await tool.call(api, parsed)
        except ApiRefusal as refusal:
            shown.called(name, arguments, failed=True)
            return _result({"error": refusal.detail}), True
        given = parsed.model_dump(mode="json", exclude_none=True)
        shown.called(name, given, failed=False)
        shown.saw(name, given, answer)
        return _result(answer), False
