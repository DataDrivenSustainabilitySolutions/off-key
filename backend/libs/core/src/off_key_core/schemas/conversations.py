"""Chats as the web app, the hosted assistant and agent keys see them.

A message is a list of parts. Text is what was said; the other parts point at
what the app shows beside it: the readings in question, a design on the
canvas, a test in Designs, a proposal a member can start, a component an agent
wrote and a replay of it, or a question with choices to tap.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=200)]

MAX_PARTS = 12
MAX_TEXT = 20_000
MAX_STEPS = 40


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TextPart(_Part):
    type: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=MAX_TEXT, description="Markdown.")


class ReadingsPart(_Part):
    type: Literal["readings"] = "readings"
    reading_ids: list[Identifier] = Field(
        min_length=1, max_length=64, description="The readings this is about."
    )


ReferenceKind = Literal[
    "monitor",
    "dataset",
    "device",
    "group",
    "broker",
    "component",
    "graph",
    "alarm",
    "health",
]


class Reference(_Part):
    kind: ReferenceKind = Field(description="What kind of item in the app this is.")
    id: Identifier = Field(description="The item's stable identifier.")
    label: str | None = Field(
        default=None, max_length=160, description="Human-readable name."
    )
    start: str | None = Field(
        default=None, max_length=64, description="Optional ISO 8601 window start."
    )
    end: str | None = Field(
        default=None, max_length=64, description="Optional ISO 8601 window end."
    )


class ReferencesPart(_Part):
    type: Literal["references"] = "references"
    references: list[Reference] = Field(
        min_length=1,
        max_length=32,
        description="Structured items in the app this message is about.",
    )


class DesignPart(_Part):
    type: Literal["design"] = "design"
    name: str | None = Field(default=None, max_length=120)
    definition: dict[str, Any] = Field(
        description=(
            "The design, as get_design or edit_design returned its `definition`."
        )
    )
    layout: dict[str, Any] | None = Field(
        default=None, description="Its `layout`, so it opens well on the canvas."
    )
    bindings: dict[str, str] | None = Field(
        default=None, description="The reading each input slot monitors."
    )


class TestPart(_Part):
    type: Literal["test"] = "test"
    run_id: Identifier = Field(description="The `run_id` test_design answered with.")


class ProposalPart(_Part):
    type: Literal["proposal"] = "proposal"
    proposal_id: Identifier = Field(
        description="The proposal propose_design made, for the member to start."
    )


class ComponentPart(_Part):
    type: Literal["component"] = "component"
    component_id: Identifier = Field(
        description="A library version, as write_component answered its `id`."
    )


class ReplayPart(_Part):
    type: Literal["replay"] = "replay"
    component_id: Identifier
    replay_id: Identifier = Field(
        description="A replay of that version, as replay_component answered its `id`."
    )


class GraphPart(_Part):
    type: Literal["graph"] = "graph"
    saved_graph_id: Identifier | None = Field(
        default=None,
        description="Saved graph id when persisted in /v1/components/graphs.",
    )
    name: str | None = Field(default=None, max_length=120)
    graph: dict[str, Any] = Field(
        description="An aberration.graph/1 component graph document."
    )
    layout: dict[str, Any] | None = Field(
        default=None, description="Optional composer node positions."
    )
    bindings: dict[str, list[Identifier]] | None = Field(
        default=None, description="Optional reading IDs bound per graph input."
    )
    replay: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional compact graph replay summary (ticks, passed, fired_count, "
            "label_evaluation)."
        ),
    )


class ChoicesPart(_Part):
    type: Literal["choices"] = "choices"
    question: str = Field(min_length=1, max_length=500)
    options: list[Annotated[str, StringConstraints(min_length=1, max_length=120)]] = (
        Field(min_length=2, max_length=6, description="What the member can tap.")
    )


class Step(_Part):
    tool: Identifier = Field(description="The tool the agent called.")
    reading_id: Identifier | None = Field(
        default=None, description="The reading it called it about, if one."
    )
    failed: bool = Field(default=False, description="Whether the call failed.")


class StepsPart(_Part):
    """What the agent did to answer, so the member can follow its work."""

    type: Literal["steps"] = "steps"
    steps: list[Step] = Field(min_length=1, max_length=MAX_STEPS)


Part = Annotated[
    TextPart
    | ReadingsPart
    | ReferencesPart
    | DesignPart
    | TestPart
    | ProposalPart
    | ComponentPart
    | ReplayPart
    | GraphPart
    | ChoicesPart
    | StepsPart,
    Field(discriminator="type"),
]
ConversationState = Literal["idle", "waiting", "working", "failed"]
Responder = Literal["assistant", "agent"]


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parts: list[Part] = Field(min_length=1, max_length=MAX_PARTS)


class MessageView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    author: Literal["member", "agent"]
    author_name: str
    parts: list[Part]
    created_at: datetime


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title | None = Field(
        default=None, description="Left out, the first words of the message name it."
    )
    responder: Responder = Field(
        default="assistant",
        description=(
            "`assistant` for the assistant the server runs with its Anthropic "
            "API key, or `agent` for the agent key named by `agent_id`."
        ),
    )
    agent_id: int | None = Field(
        default=None, description="The agent key that answers, with `agent`."
    )
    message: MessageCreate | None = Field(
        default=None, description="The member's first message."
    )


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    responder: Responder | None = None
    agent_id: int | None = None


class ConversationSummary(BaseModel):
    id: str
    title: str
    responder: Responder
    agent_id: int | None = Field(
        description="The agent key that answers; none for the assistant."
    )
    agent_name: str | None = Field(description="The agent that answers.")
    state: ConversationState = Field(
        description=(
            "`idle` waits for the member, `waiting` for the agent, `working` "
            "while the assistant runs, `failed` when its last run stopped short."
        )
    )
    problem: str | None = Field(description="Why the last run stopped short.")
    created_at: datetime
    updated_at: datetime


class ConversationView(ConversationSummary):
    messages: list[MessageView] = Field(
        description="Oldest first; with `after`, only the newer ones."
    )


class ConversationAgent(BaseModel):
    """An agent key a member may name to answer a conversation."""

    id: int
    name: str


class AssistantStatus(BaseModel):
    available: bool = Field(description="Whether the server can run the assistant now.")
    model: str | None = Field(description="The Claude model it runs.")
    reason: str | None = Field(description="Why it is not available, in plain words.")
