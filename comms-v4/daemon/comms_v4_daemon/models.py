"""Pydantic response models for comms v4 read APIs."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str


class Agent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    role: str
    status: str
    current_task: str | None
    last_seen: int | None
    created_at: int


class Archetype(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    label: str
    summary: str
    default_queues: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    brief_path: str | None
    state: str
    assigned_to: str | None
    territory_id: str | None
    priority: str
    evidence: dict[str, Any]
    created_at: int
    updated_at: int


class TaskDetail(Task):
    dependencies: list[str]


class Territory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    domain: str
    svg_path: str | None
    centroid_x: float | None
    centroid_y: float | None
    state: str
    notes: str | None


class MapSnapshot(BaseModel):
    territories: list[Territory]
    agents: list[Agent]
    tasks: list[Task]
    recent_activity: list[dict[str, Any]]


class DocPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    exists: bool
    title: str | None
    headings: list[str]
    excerpt: str | None


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    from_agent: str
    to_agent: str | None
    task_id: str | None
    re_message_id: str | None
    subject: str
    body: str
    priority: str
    status: str
    verbosity: str
    created_at: int


class MessageCreate(BaseModel):
    from_agent: str
    to_agent: str | None = None
    task_id: str | None = None
    re_message_id: str | None = None
    subject: str
    body: str
    priority: str = "normal"
    verbosity: str = "terse"


class AgentStatusUpdate(BaseModel):
    state: str
    current_task: str | None = None
    note: str | None = None


class TaskCreate(BaseModel):
    id: str
    title: str
    brief_path: str | None = None
    deps: list[str] = []
    territory: str | None = None
    priority: str = "normal"


class TaskStateUpdate(BaseModel):
    state: str
    evidence: dict[str, Any] | None = None


class TaskAssign(BaseModel):
    agent_id: str


class TaskDependencyCreate(BaseModel):
    depends_on: str


class TicketBase(BaseModel):
    id: str
    type: str = "feat"
    priority: str = "P2"
    status: str = "open"
    assignee: str = "unassigned"
    queue: str = "orchestrator-route"
    parent_id: str | None = None
    title: str
    body_md: str = ""
    acceptance: str = ""
    created_by: str = "unknown"
    closeout_ref: str = ""
    blocked_reason: str = ""
    blocked_by: list[str] = Field(default_factory=list)
    blocks: list[str] = Field(default_factory=list)
    code_surface: list[str] = Field(default_factory=list)
    commits: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)


class TicketCreate(TicketBase):
    created_at: int | None = None


class Ticket(TicketBase):
    model_config = ConfigDict(extra="forbid")

    created_at: int
    updated_at: int


class TicketPatch(BaseModel):
    status: str | None = None
    assignee: str | None = None
    queue: str | None = None
    priority: str | None = None
    closeout_ref: str | None = None
    blocked_reason: str | None = None
    commits: list[str] | None = None
    agent: str = "unknown"
    reason: str = ""


class TicketImportRequest(BaseModel):
    glob: str


class TicketExportRequest(BaseModel):
    directory: str


class TicketImportResult(BaseModel):
    imported: int
    tickets: list[Ticket]


class TicketExportResult(BaseModel):
    exported: int
    directory: str


class TicketGantt(BaseModel):
    lines: list[str]
