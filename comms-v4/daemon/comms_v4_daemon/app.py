"""FastAPI application for comms v4."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import time

import anyio
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from . import bridge
from . import db
from .events import event_hub
from .models import Agent, Archetype, DocPreview, HealthResponse, MapSnapshot, Task, TaskDetail, Territory
from .models import AgentStatusUpdate, Message, MessageCreate, TaskAssign, TaskCreate
from .models import TaskDependencyCreate, TaskStateUpdate
from .models import Ticket, TicketCreate, TicketExportRequest, TicketExportResult
from .models import TicketGantt, TicketImportRequest, TicketImportResult, TicketPatch

COMMS_V4_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_ROOT = COMMS_V4_ROOT / "frontend"
REPO_ROOT = COMMS_V4_ROOT.parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.initialize_database()
    yield


app = FastAPI(
    title="Agent C2 comms daemon",
    version=__version__,
    docs_url="/docs",
    redoc_url=None,
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=FRONTEND_ROOT / "static"), name="static")


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service="comms-v4-daemon",
        version=__version__,
    )


@app.get("/", response_class=FileResponse)
def index() -> FileResponse:
    return FileResponse(FRONTEND_ROOT / "index.html")


@app.get("/agents", response_model=list[Agent])
def agents() -> list[Agent]:
    return db.list_agents()


@app.get("/archetypes", response_model=list[Archetype])
def archetypes() -> list[Archetype]:
    return db.list_archetypes()


@app.get("/agents/{agent_id}", response_model=Agent)
def agent(agent_id: str) -> Agent:
    found = db.get_agent(agent_id)
    if not found:
        raise HTTPException(status_code=404, detail="agent not found")
    return found


@app.get("/tasks", response_model=list[Task])
def tasks(state: str | None = None, territory: str | None = None) -> list[Task]:
    return db.list_tasks(state=state, territory=territory)


@app.get("/tasks/ready", response_model=list[Task])
def ready_tasks() -> list[Task]:
    return db.list_ready_tasks()


@app.get("/tasks/critical-path", response_model=list[Task])
def critical_path(target: str = "demo-0-visual") -> list[Task]:
    try:
        return db.critical_path(target)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/tasks/{task_id}", response_model=TaskDetail)
def task(task_id: str) -> TaskDetail:
    found = db.get_task(task_id)
    if not found:
        raise HTTPException(status_code=404, detail="task not found")
    return found


@app.get("/tickets", response_model=list[Ticket])
def tickets(
    status: str | None = None,
    queue: str | None = None,
    ticket_type: str | None = Query(None, alias="type"),
    priority: str | None = None,
    label: str | None = None,
) -> list[Ticket]:
    return db.list_tickets(
        status=status,
        queue=queue,
        type=ticket_type,
        priority=priority,
        label=label,
    )


@app.get("/tickets/gantt", response_model=TicketGantt)
def tickets_gantt(queue: str | None = None) -> TicketGantt:
    return db.ticket_gantt(queue=queue)


@app.get("/tickets/{ticket_id}", response_model=Ticket)
def ticket(ticket_id: str) -> Ticket:
    found = db.get_ticket(ticket_id)
    if not found:
        raise HTTPException(status_code=404, detail="ticket not found")
    return found


@app.get("/tickets/{ticket_id}/dependencies", response_model=list[Ticket])
def ticket_dependencies(ticket_id: str) -> list[Ticket]:
    try:
        return db.ticket_dependency_graph(ticket_id)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.post("/tickets", response_model=Ticket)
def post_ticket(payload: TicketCreate) -> Ticket:
    try:
        created = db.create_ticket(payload)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _publish("ticket_change", created.model_dump())
    return created


@app.patch("/tickets/{ticket_id}", response_model=Ticket)
def patch_ticket(ticket_id: str, payload: TicketPatch) -> Ticket:
    try:
        updated = db.patch_ticket(ticket_id, payload)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _publish("ticket_change", updated.model_dump())
    return updated


@app.post("/tickets/import", response_model=TicketImportResult)
def import_tickets(payload: TicketImportRequest) -> TicketImportResult:
    try:
        result = db.import_tickets_from_glob(payload.glob)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _publish("ticket_import", result.model_dump())
    return result


@app.post("/tickets/export", response_model=TicketExportResult)
def export_tickets(payload: TicketExportRequest) -> TicketExportResult:
    try:
        return db.export_tickets_to_markdown(payload.directory)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/territories", response_model=list[Territory])
def territories() -> list[Territory]:
    return db.list_territories()


@app.get("/map", response_model=MapSnapshot)
def map_snapshot() -> MapSnapshot:
    return MapSnapshot(
        territories=db.list_territories(),
        agents=db.list_agents(),
        tasks=db.list_tasks(),
        recent_activity=[],
    )


@app.get("/docs/preview", response_model=DocPreview)
def doc_preview(path: str) -> DocPreview:
    target = _resolve_doc_path(path)
    if not target.exists():
        return DocPreview(path=path, exists=False, title=None, headings=[], excerpt=None)
    if not target.is_file() or target.suffix.lower() != ".md":
        raise HTTPException(status_code=400, detail="only markdown files can be previewed")
    text = target.read_text(encoding="utf-8", errors="replace")
    return DocPreview(
        path=path,
        exists=True,
        title=_markdown_title(text, target),
        headings=_markdown_headings(text),
        excerpt=_markdown_excerpt(text),
    )


@app.get("/messages", response_model=list[Message])
def messages(to: str | None = None, since: int | None = None) -> list[Message]:
    return db.list_messages(to_agent=to, since=since)


@app.post("/messages", response_model=Message)
def post_message(payload: MessageCreate) -> Message:
    try:
        message = db.create_message(payload)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    bridge.write_message(message)
    _publish("message", message.model_dump())
    return message


@app.post("/agents/{agent_id}/status", response_model=Agent)
def post_agent_status(agent_id: str, payload: AgentStatusUpdate) -> Agent:
    try:
        agent = db.set_agent_status(agent_id, payload)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    bridge.write_agent_status(agent, payload.note)
    _publish("status_change", agent.model_dump())
    return agent


@app.post("/tasks", response_model=TaskDetail)
def post_task(payload: TaskCreate) -> TaskDetail:
    try:
        created = db.create_task(payload)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _publish("task_state_change", created.model_dump())
    return created


@app.post("/tasks/{task_id}/state", response_model=TaskDetail)
def post_task_state(task_id: str, payload: TaskStateUpdate) -> TaskDetail:
    try:
        updated = db.set_task_state(task_id, payload)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _publish("task_state_change", updated.model_dump())
    return updated


@app.post("/tasks/{task_id}/assign", response_model=TaskDetail)
def post_task_assign(task_id: str, payload: TaskAssign) -> TaskDetail:
    try:
        updated = db.assign_task(task_id, payload)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _publish("task_state_change", updated.model_dump())
    return updated


@app.post("/tasks/{task_id}/dependencies", response_model=TaskDetail)
def post_task_dependency(task_id: str, payload: TaskDependencyCreate) -> TaskDetail:
    try:
        updated = db.add_task_dependency(task_id, payload)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    _publish("task_state_change", updated.model_dump())
    return updated


@app.websocket("/events")
async def websocket_events(websocket: WebSocket) -> None:
    await event_hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        event_hub.disconnect(websocket)


def _publish(event_type: str, payload: object) -> None:
    event = {
        "type": event_type,
        "payload": payload,
        "created_at": int(time.time() * 1000),
    }
    event_hub.record(event)
    try:
        anyio.from_thread.run(event_hub.broadcast, event)
    except RuntimeError:
        pass


def _resolve_doc_path(path: str) -> Path:
    requested = Path(path)
    if requested.is_absolute():
        raise HTTPException(status_code=400, detail="path must be repo-relative")
    target = (REPO_ROOT / requested).resolve()
    try:
        target.relative_to(REPO_ROOT.resolve())
    except ValueError as error:
        raise HTTPException(status_code=400, detail="path escapes repository root") from error
    return target


def _markdown_title(text: str, path: Path) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line.removeprefix("# ").strip()
    return path.stem.replace("-", " ")


def _markdown_headings(text: str) -> list[str]:
    headings = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                headings.append(heading)
        if len(headings) >= 8:
            break
    return headings


def _markdown_excerpt(text: str) -> str | None:
    lines = []
    in_fence = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line or line.startswith("#") or line.startswith("---"):
            continue
        lines.append(line)
        if len(" ".join(lines)) >= 520:
            break
    excerpt = " ".join(lines)
    return excerpt[:620] if excerpt else None
