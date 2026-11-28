import asyncio
import hmac
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from starlette.routing import Route

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.agent_service import (
    fetch_mcp_capabilities,
    get_default_mcp_transport,
    open_mcp_session,
    process_message,
    read_mcp_resource_uri,
    render_mcp_prompt,
)
from database.db import engine
from mcp_server.task_server import mcp as taskpulse_mcp
from services.calendar_service import (
    check_calendar_connection,
    create_event,
    delete_event,
    list_events,
    update_event,
)
from services.gemini_client import MODEL, get_gemini_api_key, get_gemini_client
from services.gmail_service import check_gmail_connection, list_recent_emails
from services.reminder_service import check_reminder_worker_status
from services.task_workflow import (
    complete_task as workflow_complete_task,
    create_task as workflow_create_task,
    delete_task as workflow_delete_task,
    update_task as workflow_update_task,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("taskpulse.api")

IST = ZoneInfo("Asia/Kolkata")

# Prepare Streamable HTTP MCP sub-application once and manage its session lifecycle in FastAPI lifespan.
_mcp_http_starlette = taskpulse_mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with taskpulse_mcp.session_manager.run():
        yield


app = FastAPI(
    title="TASKPULSE",
    description="AI-Powered Task & Reminder Automation",
    version="1.3.0",
    lifespan=lifespan,
)


def verify_api_auth(authorization: str | None = Header(default=None)) -> None:
    """Enforce Bearer token auth when TASKPULSE_API_TOKEN is set or in production mode."""
    configured_token = os.getenv("TASKPULSE_API_TOKEN", "").strip()
    env_mode = os.getenv("TASKPULSE_ENV", "development").strip().lower()

    if not configured_token:
        if env_mode == "production":
            raise HTTPException(
                status_code=503,
                detail="API authentication token is required in production mode.",
            )
        return

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid Authorization header.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    provided = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(provided, configured_token):
        raise HTTPException(
            status_code=401,
            detail="Invalid API authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


# Mount official Streamable HTTP MCP endpoint at /mcp (with Bearer auth guard when enabled)
class _GuardedMcpAsgi:
    def __init__(self, target_asgi):
        self._target = target_asgi

    async def __call__(self, scope, receive, send):
        configured_token = os.getenv("TASKPULSE_API_TOKEN", "").strip()
        env_mode = os.getenv("TASKPULSE_ENV", "development").strip().lower()
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        auth_hdr = headers.get("authorization")
        if not configured_token and env_mode == "production":
            res = json.dumps({"detail": "API authentication token is required in production mode."}).encode()
            await send({"type": "http.response.start", "status": 503, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": res})
            return
        if configured_token:
            if not auth_hdr or not auth_hdr.startswith("Bearer ") or not hmac.compare_digest(auth_hdr.removeprefix("Bearer ").strip(), configured_token):
                res = json.dumps({"detail": "Unauthorized"}).encode()
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": res})
                return
        await self._target(scope, receive, send)


for _route in _mcp_http_starlette.routes:
    if isinstance(_route, Route) and _route.path == taskpulse_mcp.settings.streamable_http_path:
        app.add_route(
            taskpulse_mcp.settings.streamable_http_path,
            _GuardedMcpAsgi(_route.endpoint),
            methods=["GET", "POST", "DELETE"],
        )


# ==========================================
# REQUEST MODELS
# ==========================================


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    priority: str = "medium"
    due_at: datetime


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    priority: str | None = None
    status: str | None = None
    due_at: datetime | None = None


class ChatMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=5000)


class ChatRequest(BaseModel):
    message: str = Field(default="", max_length=5000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=20)
    prompt_name: str | None = None
    prompt_args: dict[str, str] | None = None
    transport: str | None = None
    allow_sampling: bool = False
    elicitation_responses: dict[str, Any] | None = None
    elicitation_action: str = "accept"


class PromptRenderRequest(BaseModel):
    prompt_name: str = Field(min_length=1, max_length=120)
    arguments: dict[str, str] = Field(default_factory=dict)
    transport: str | None = None


class CalendarEventCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    start_time: datetime
    end_time: datetime
    description: str = Field(default="", max_length=5000)


class CalendarEventUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=5000)
    start_time: datetime | None = None
    end_time: datetime | None = None


# ==========================================
# HELPERS
# ==========================================


def normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=IST)
    return value.astimezone(IST)


def validate_priority(priority: str) -> None:
    if priority not in ("low", "medium", "high"):
        raise HTTPException(status_code=400, detail="Priority must be low, medium, or high")


def validate_status(status: str) -> None:
    if status not in ("pending", "in_progress", "completed"):
        raise HTTPException(status_code=400, detail="Status must be pending, in_progress, or completed")


def _record_activity(action: str, details: dict, task_id=None) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("""
                INSERT INTO activity_logs (task_id, action, details)
                VALUES (:task_id, :action, CAST(:details AS jsonb))
            """),
            {"task_id": task_id, "action": action, "details": json.dumps(details)},
        )


def _sanitize_workflow_detail(result: dict) -> dict:
    safe = {
        "success": bool(result.get("success")),
        "message": result.get("message", "Operation failed."),
    }
    if "task" in result:
        safe["task"] = result["task"]
    if "calendar_synced" in result:
        safe["calendar_synced"] = result["calendar_synced"]
    if "reminder_scheduled" in result:
        safe["reminder_scheduled"] = result["reminder_scheduled"]
    return safe


# ==========================================
# PUBLIC HEALTH ENDPOINTS
# ==========================================


@app.get("/")
def home():
    return {
        "success": True,
        "message": "Welcome to TASKPULSE!",
        "tagline": "Stay on track. Never miss a moment.",
        "status": "Running",
    }


@app.get("/health")
def health_check():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {
            "success": True,
            "application": "TASKPULSE",
            "database": "Connected",
            "status": "Healthy",
        }
    except Exception as exc:
        logger.warning("Database health check failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Database connection failed")


# ==========================================
# TASK ENDPOINTS (SHARED WORKFLOW LAYER)
# ==========================================


@app.post("/tasks", status_code=201, dependencies=[Depends(verify_api_auth)])
def create_task(task: TaskCreate):
    title = task.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Task title cannot be empty")
    validate_priority(task.priority)
    due_at = normalize_datetime(task.due_at)

    try:
        result = workflow_create_task(title, task.description, due_at, task.priority)
        if not result.get("success"):
            raise HTTPException(status_code=502, detail=_sanitize_workflow_detail(result))
        return result
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("create_task failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to create task")


@app.get("/tasks", dependencies=[Depends(verify_api_auth)])
def get_tasks(
    status: str = Query(default="all"),
    priority: str = Query(default="all"),
    search: str = Query(default=""),
):
    allowed_statuses = ("all", "pending", "in_progress", "completed")
    allowed_priorities = ("all", "low", "medium", "high")
    if status not in allowed_statuses:
        raise HTTPException(status_code=400, detail="Invalid task status")
    if priority not in allowed_priorities:
        raise HTTPException(status_code=400, detail="Invalid task priority")

    try:
        search_clean = search.strip()
        query = text("""
            SELECT *
            FROM tasks
            WHERE (:status = 'all' OR status = :status)
              AND (:priority = 'all' OR priority = :priority)
              AND (
                  :search = ''
                  OR LOWER(title) LIKE :pattern
                  OR LOWER(COALESCE(description, '')) LIKE :pattern
              )
            ORDER BY due_at ASC
        """)
        with engine.connect() as connection:
            result = connection.execute(
                query,
                {
                    "status": status,
                    "priority": priority,
                    "search": search_clean,
                    "pattern": f"%{search_clean.lower()}%",
                },
            )
            tasks = [dict(row) for row in result.mappings().all()]

        return {"success": True, "count": len(tasks), "tasks": tasks}
    except Exception as error:
        logger.warning("get_tasks failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to retrieve tasks")


@app.get("/tasks/{task_id}", dependencies=[Depends(verify_api_auth)])
def get_task(task_id: UUID):
    try:
        with engine.connect() as connection:
            task = (
                connection.execute(
                    text("SELECT * FROM tasks WHERE id = :task_id"),
                    {"task_id": str(task_id)},
                )
                .mappings()
                .first()
            )
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        return {"success": True, "task": dict(task)}
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("get_task failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to retrieve task")


@app.put("/tasks/{task_id}", dependencies=[Depends(verify_api_auth)])
def update_task(task_id: UUID, task: TaskUpdate):
    updates = task.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Provide at least one field to update")

    if "title" in updates:
        if updates["title"] is None or not updates["title"].strip():
            raise HTTPException(status_code=400, detail="Task title cannot be empty")
        updates["title"] = updates["title"].strip()

    if "priority" in updates:
        if updates["priority"] is None:
            raise HTTPException(status_code=400, detail="Priority cannot be empty")
        validate_priority(updates["priority"])

    if "status" in updates:
        if updates["status"] is None:
            raise HTTPException(status_code=400, detail="Status cannot be empty")
        validate_status(updates["status"])

    if "due_at" in updates:
        if updates["due_at"] is None:
            raise HTTPException(status_code=400, detail="Due date cannot be empty")
        updates["due_at"] = normalize_datetime(updates["due_at"])

    allowed_fields = {"title", "description", "priority", "status", "due_at"}
    clean_updates = {key: value for key, value in updates.items() if key in allowed_fields}
    try:
        result = workflow_update_task(task_id, clean_updates)
        if result.get("status_code") == 404:
            raise HTTPException(status_code=404, detail="Task not found")
        if not result.get("success"):
            raise HTTPException(status_code=502, detail=_sanitize_workflow_detail(result))
        return result
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("update_task failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to update task")


@app.delete("/tasks/{task_id}", dependencies=[Depends(verify_api_auth)])
def delete_task(task_id: UUID):
    try:
        result = workflow_delete_task(task_id)
        if result.get("status_code") == 404:
            raise HTTPException(status_code=404, detail="Task not found")
        if not result.get("success"):
            raise HTTPException(status_code=409, detail=_sanitize_workflow_detail(result))
        return result
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("delete_task failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to delete task")


@app.patch("/tasks/{task_id}/complete", dependencies=[Depends(verify_api_auth)])
def mark_task_complete(task_id: UUID):
    try:
        result = workflow_complete_task(task_id)
        if result.get("status_code") == 404:
            raise HTTPException(status_code=404, detail="Task not found")
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=_sanitize_workflow_detail(result))
        return result
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("mark_task_complete failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to complete task")


# ==========================================
# GEMINI + MCP AI CHAT & MCP DISCOVERY
# ==========================================


@app.post("/chat", dependencies=[Depends(verify_api_auth)])
async def chat(request: ChatRequest):
    user_message = request.message.strip()
    if not user_message and not request.prompt_name:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    try:
        history = [message.model_dump() for message in request.history[-20:]]
        kwargs: dict[str, Any] = {}
        if request.prompt_name:
            kwargs["prompt_name"] = request.prompt_name
            kwargs["prompt_args"] = request.prompt_args
        if request.transport:
            kwargs["transport"] = request.transport
        if request.allow_sampling:
            kwargs["allow_sampling"] = True
        if request.elicitation_responses is not None:
            kwargs["elicitation_responses"] = request.elicitation_responses
            kwargs["elicitation_action"] = request.elicitation_action

        result = await process_message(user_message, history, **kwargs)
        return {
            "success": True,
            "message": "AI request processed successfully",
            "response": result.get("reply", ""),
            "transport": result.get("transport", get_default_mcp_transport()),
            "tools_used": result.get("tools_used", []),
            "resources_read": result.get("resources_read", []),
            "notifications": result.get("notifications", []),
            "progress_events": result.get("progress_events", []),
            "sampling_events": result.get("sampling_events", []),
            "elicitation_events": result.get("elicitation_events", []),
            "agent_result": result,
        }
    except ValueError as error:
        logger.warning("AI chat configuration error: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="AI assistant is not configured.")
    except Exception as error:
        logger.warning("AI Agent error: %s", type(error).__name__)
        raise HTTPException(
            status_code=500,
            detail="AI agent request failed. Verify Gemini API connectivity and MCP server health.",
        )


@app.get("/api/mcp/capabilities", dependencies=[Depends(verify_api_auth)])
async def mcp_capabilities(transport: str | None = Query(default=None)):
    try:
        coro = fetch_mcp_capabilities(transport=transport) if transport is not None else fetch_mcp_capabilities()
        caps = await asyncio.wait_for(coro, timeout=15)
        return {"success": True, **caps}
    except Exception as error:
        logger.warning("mcp_capabilities failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Unable to query MCP server capabilities.")


@app.get("/api/mcp/resources", dependencies=[Depends(verify_api_auth)])
async def mcp_read_resource(uri: str = Query(min_length=12), transport: str | None = Query(default=None)):
    if not uri.startswith("taskpulse://"):
        raise HTTPException(status_code=400, detail="Resource URI must start with taskpulse://")
    try:
        coro = read_mcp_resource_uri(uri, transport=transport) if transport is not None else read_mcp_resource_uri(uri)
        return await asyncio.wait_for(coro, timeout=15)
    except Exception as error:
        logger.warning("mcp_read_resource failed: %s", type(error).__name__)
        raise HTTPException(status_code=404, detail="Requested MCP resource could not be read.")


@app.post("/api/mcp/prompts/render", dependencies=[Depends(verify_api_auth)])
async def mcp_render_prompt(payload: PromptRenderRequest):
    try:
        coro = (
            render_mcp_prompt(payload.prompt_name, payload.arguments, transport=payload.transport)
            if payload.transport is not None
            else render_mcp_prompt(payload.prompt_name, payload.arguments)
        )
        return await asyncio.wait_for(coro, timeout=15)
    except Exception as error:
        logger.warning("mcp_render_prompt failed: %s", type(error).__name__)
        raise HTTPException(status_code=400, detail="Unable to render MCP prompt.")


# ==========================================
# CALENDAR, REMINDERS, EMAIL & ACTIVITY
# ==========================================


@app.get("/api/calendar-events", dependencies=[Depends(verify_api_auth)])
def calendar_events():
    try:
        calendar_result = list_events(max_results=100)
        if not calendar_result.get("success"):
            raise HTTPException(
                status_code=503,
                detail=calendar_result.get("message", "Calendar is unavailable."),
            )
        with engine.connect() as connection:
            rows = (
                connection.execute(
                    text("""
                        SELECT ce.id, ce.task_id, ce.google_event_id, ce.event_status,
                               ce.created_at, t.title AS task_title
                        FROM calendar_events ce
                        LEFT JOIN tasks t ON t.id = ce.task_id
                    """)
                )
                .mappings()
                .all()
            )
        linked = {row["google_event_id"]: dict(row) for row in rows if row["google_event_id"]}
        events = []
        for event in calendar_result.get("events", []):
            relation = linked.get(event.get("event_id"), {})
            events.append(
                {
                    **event,
                    "task_id": str(relation["task_id"]) if relation.get("task_id") else None,
                    "task_title": relation.get("task_title"),
                    "event_status": relation.get("event_status", "external"),
                }
            )
        return {
            "success": True,
            "count": len(events),
            "synced_at": datetime.now(IST).isoformat(),
            "events": events,
        }
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("calendar_events failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to retrieve calendar events.")


@app.post("/api/calendar-events", status_code=201, dependencies=[Depends(verify_api_auth)])
def create_calendar_event(event: CalendarEventCreate):
    title = event.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Event title cannot be empty.")
    start = normalize_datetime(event.start_time)
    end = normalize_datetime(event.end_time)
    if end <= start:
        raise HTTPException(status_code=400, detail="Event end time must be after start time.")
    result = create_event(title, start, end, event.description)
    if not result.get("success"):
        raise HTTPException(status_code=502, detail=result.get("message", "Calendar event creation failed."))
    _record_activity("calendar_event_created", {"event_id": result.get("event_id"), "title": title})
    return result


@app.put("/api/calendar-events/{event_id}", dependencies=[Depends(verify_api_auth)])
def update_calendar_event(event_id: str, event: CalendarEventUpdate):
    updates = event.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Provide at least one event field to update.")
    if "title" in updates:
        updates["title"] = updates["title"].strip()
        if not updates["title"]:
            raise HTTPException(status_code=400, detail="Event title cannot be empty.")
    for field in ("start_time", "end_time"):
        if field in updates and updates[field] is not None:
            updates[field] = normalize_datetime(updates[field])
    result = update_event(
        event_id=event_id,
        summary=updates.get("title"),
        description=updates.get("description"),
        start_time=updates.get("start_time"),
        end_time=updates.get("end_time"),
    )
    if not result.get("success"):
        raise HTTPException(status_code=502, detail=result.get("message", "Calendar event update failed."))
    _record_activity("calendar_event_updated", {"event_id": event_id})
    return result


@app.delete("/api/calendar-events/{event_id}", dependencies=[Depends(verify_api_auth)])
def remove_calendar_event(event_id: str):
    result = delete_event(event_id)
    if not result.get("success") and result.get("error_code") != 404:
        raise HTTPException(status_code=502, detail=result.get("message", "Calendar event deletion failed."))
    _record_activity("calendar_event_deleted", {"event_id": event_id})
    return {"success": True, "message": "Calendar event is deleted or no longer exists."}


@app.get("/api/reminders", dependencies=[Depends(verify_api_auth)])
def reminder_status():
    try:
        with engine.connect() as connection:
            rows = (
                connection.execute(
                    text("""
                        SELECT r.id, r.task_id, r.reminder_time, r.sent_status,
                               r.sent_at, r.created_at, t.title AS task_title,
                               t.due_at AS task_due_at, t.priority AS task_priority
                        FROM reminders r
                        LEFT JOIN tasks t ON t.id = r.task_id
                        ORDER BY r.reminder_time ASC
                    """)
                )
                .mappings()
                .all()
            )
        return {"success": True, "count": len(rows), "reminders": [dict(row) for row in rows]}
    except Exception as error:
        logger.warning("reminder_status failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to retrieve reminders.")


@app.patch("/api/reminders/{reminder_id}/cancel", dependencies=[Depends(verify_api_auth)])
def cancel_reminder(reminder_id: UUID):
    try:
        with engine.begin() as connection:
            reminder = (
                connection.execute(
                    text("""
                        UPDATE reminders
                        SET sent_status = 'cancelled'
                        WHERE id = :reminder_id AND sent_status = 'pending'
                        RETURNING task_id
                    """),
                    {"reminder_id": str(reminder_id)},
                )
                .mappings()
                .first()
            )
            if reminder is None:
                exists = connection.execute(
                    text("SELECT sent_status FROM reminders WHERE id = :reminder_id"),
                    {"reminder_id": str(reminder_id)},
                ).scalar_one_or_none()
                if exists is None:
                    raise HTTPException(status_code=404, detail="Reminder not found.")
                raise HTTPException(status_code=409, detail="Only pending reminders can be cancelled.")
            connection.execute(
                text("""
                    INSERT INTO activity_logs (task_id, action, details)
                    VALUES (:task_id, 'reminder_cancelled', CAST(:details AS jsonb))
                """),
                {
                    "task_id": reminder["task_id"],
                    "details": json.dumps({"reminder_id": str(reminder_id)}),
                },
            )
        return {"success": True, "message": "Reminder cancelled."}
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("cancel_reminder failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to cancel reminder.")


@app.get("/api/emails", dependencies=[Depends(verify_api_auth)])
def recent_emails(max_results: int = Query(default=10, ge=1, le=50)):
    result = list_recent_emails(max_results=max_results)
    if not result.get("success"):
        raise HTTPException(status_code=503, detail=result.get("message", "Gmail is unavailable."))
    return {"success": True, "count": len(result.get("emails", [])), "emails": result.get("emails", [])}


@app.get("/api/activity", dependencies=[Depends(verify_api_auth)])
def activity(limit: int = Query(default=50, ge=1, le=200)):
    try:
        with engine.connect() as connection:
            rows = (
                connection.execute(
                    text("""
                        SELECT id, task_id, action, details, created_at
                        FROM activity_logs
                        ORDER BY created_at DESC
                        LIMIT :limit
                    """),
                    {"limit": limit},
                )
                .mappings()
                .all()
            )
        return {"success": True, "count": len(rows), "activity": [dict(row) for row in rows]}
    except Exception as error:
        logger.warning("activity failed: %s", type(error).__name__)
        raise HTTPException(status_code=500, detail="Unable to retrieve activity logs.")


async def _check_mcp_server() -> dict[str, Any]:
    async with open_mcp_session(transport="stdio") as session:
        tools = await asyncio.wait_for(session.list_tools(), timeout=8)
        resources = await asyncio.wait_for(session.list_resources(), timeout=8)
        templates = await asyncio.wait_for(session.list_resource_templates(), timeout=8)
        prompts = await asyncio.wait_for(session.list_prompts(), timeout=8)
        return {
            "tools": len(tools.tools),
            "resources": len(resources.resources),
            "templates": len(templates.resourceTemplates),
            "prompts": len(prompts.prompts),
            "transports": ["stdio", "streamable-http"],
        }


@app.get("/api/status", dependencies=[Depends(verify_api_auth)])
async def system_status():
    statuses = {}
    statuses["fastapi"] = {"status": "Connected", "message": "FastAPI service responded."}

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        statuses["database"] = {"status": "Connected", "message": "Supabase PostgreSQL query succeeded."}
    except Exception:
        statuses["database"] = {"status": "Disconnected", "message": "Database query failed."}

    if not get_gemini_api_key():
        statuses["gemini"] = {"status": "Not configured", "message": "GEMINI_API_KEY is missing."}
    else:
        try:
            gemini_client = get_gemini_client()
            await asyncio.wait_for(
                asyncio.to_thread(gemini_client.models.get, model=MODEL),
                timeout=8,
            )
            statuses["gemini"] = {"status": "Connected", "message": f"Gemini model ({MODEL}) is available."}
        except Exception:
            statuses["gemini"] = {"status": "Disconnected", "message": "Gemini model health check failed."}

    try:
        mcp_counts = await asyncio.wait_for(_check_mcp_server(), timeout=12)
        statuses["mcp"] = {
            "status": "Connected",
            "message": (
                f"MCP server responded with {mcp_counts['tools']} tools, "
                f"{mcp_counts['resources']} resources, {mcp_counts['templates']} templates, "
                f"and {mcp_counts['prompts']} prompts (stdio + streamable-http at /mcp)."
            ),
            **mcp_counts,
        }
    except Exception:
        statuses["mcp"] = {"status": "Disconnected", "message": "MCP server health check failed."}

    statuses["calendar"] = await asyncio.to_thread(check_calendar_connection)
    statuses["gmail"] = await asyncio.to_thread(check_gmail_connection)
    statuses["reminder_worker"] = await asyncio.to_thread(check_reminder_worker_status)
    statuses["checked_at"] = datetime.now(IST).isoformat()
    return {"application": "TASKPULSE", "services": statuses}


@app.get("/api/info", dependencies=[Depends(verify_api_auth)])
def api_info():
    return {
        "application": "TASKPULSE",
        "tagline": "Stay on track. Never miss a moment.",
        "version": "1.3.0",
        "timezone": "Asia/Kolkata",
        "auth_enabled": bool(os.getenv("TASKPULSE_API_TOKEN", "").strip()),
        "reminder_lead_hours": int(os.getenv("TASKPULSE_REMINDER_HOURS", "24")),
        "mcp_transports": ["stdio", "streamable-http"],
        "features": [
            "Create Tasks",
            "Get All Tasks",
            "Get Task By ID",
            "Update Tasks",
            "Complete Tasks",
            "Delete Tasks",
            "Filter & Search Tasks",
            "Database Health Check",
            "Gemini AI Chat",
            "MCP Tools, Resources, Templates, Prompts, Notifications, Sampling, Elicitation & Streamable HTTP",
            "Google Calendar Sync",
            "Gmail Reminders & Delivery History",
        ],
    }
