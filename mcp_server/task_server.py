import argparse
import json
import logging
import os
from datetime import datetime
from uuid import UUID

import mcp.types as mcp_types
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.prompts import base
from mcp.shared.exceptions import McpError
from pydantic import AnyUrl, BaseModel, Field, create_model
from sqlalchemy import text

from database.db import engine
from database.time_utils import IST, convert_to_ist
from services.calendar_service import (
    create_event,
    delete_event,
    get_event,
    list_events,
    update_event,
)
from services.task_workflow import (
    complete_task as workflow_complete_task,
    create_task as workflow_create_task,
    delete_task as workflow_delete_task,
    update_task as workflow_update_task,
)

logger = logging.getLogger("taskpulse.mcp")

mcp = FastMCP(
    "TASKPULSE",
    instructions=(
        "TASKPULSE MCP Server providing 9 task & Google Calendar tools, "
        "live Supabase resources & templates, and productivity prompts."
    ),
)


def _to_ist_iso(value) -> str | None:
    if value is None:
        return None
    if hasattr(value, "astimezone"):
        normalized = value.replace(tzinfo=IST) if value.tzinfo is None else value.astimezone(IST)
        return normalized.isoformat()
    return str(value)


def format_task(task: dict) -> dict:
    return {
        "id": str(task["id"]),
        "title": task["title"],
        "description": task["description"],
        "due_at": _to_ist_iso(task["due_at"]),
        "priority": task["priority"],
        "status": task["status"],
        "created_at": _to_ist_iso(task.get("created_at")),
        "updated_at": _to_ist_iso(task.get("updated_at")),
    }


async def _notify_progress(ctx: Context | None, progress: float, total: float, message: str) -> None:
    if ctx is None:
        return
    try:
        await ctx.report_progress(progress, total, message=message)
    except Exception:
        pass


async def _notify_log(ctx: Context | None, level: str, message: str) -> None:
    if ctx is None:
        return
    try:
        if level == "warning":
            await ctx.warning(message)
        else:
            await ctx.info(message)
    except Exception:
        pass


async def _notify_resource_change(ctx: Context | None, uris: list[str]) -> None:
    if ctx is None:
        return
    try:
        session = ctx.session
        for uri in uris:
            await session.send_resource_updated(AnyUrl(uri))
        await session.send_resource_list_changed()
    except Exception:
        pass


# ==========================================
# MCP TOOLS (9 REQUIRED TOOLS PRESERVED)
# ==========================================


@mcp.tool()
async def create_task(
    title: str,
    due_at: str,
    description: str = "",
    priority: str = "medium",
    ctx: Context | None = None,
) -> dict:
    """
    Create a task in Supabase and automatically
    synchronize it with Google Calendar and reminders.

    Date format: YYYY-MM-DD HH:MM (Asia/Kolkata IST).
    """
    try:
        if priority not in ("low", "medium", "high"):
            return {"success": False, "message": "Priority must be low, medium, or high."}
        if not title or not title.strip():
            return {"success": False, "message": "Task title cannot be empty."}

        await _notify_progress(ctx, 1, 3, "Validating task details and saving to Supabase")
        await _notify_log(ctx, "info", f"Creating task: {title.strip()}")

        due_ist = convert_to_ist(due_at)
        await _notify_progress(ctx, 2, 3, "Synchronizing Google Calendar event and reminder schedule")
        result = workflow_create_task(
            title.strip(),
            description.strip() if description else "",
            due_ist,
            priority,
        )
        if result.get("task"):
            result["task"] = format_task(result["task"])
            task_id = result["task"]["id"]
            await _notify_resource_change(
                ctx,
                [
                    "taskpulse://tasks",
                    "taskpulse://tasks/upcoming",
                    "taskpulse://productivity/summary",
                    f"taskpulse://tasks/{task_id}",
                ],
            )
        await _notify_progress(ctx, 3, 3, "Task creation workflow completed")
        return result
    except ValueError as error:
        await _notify_log(ctx, "warning", f"Task creation validation error: {error}")
        return {"success": False, "message": str(error)}
    except Exception as error:
        logger.warning("create_task failed: %s", type(error).__name__)
        await _notify_log(ctx, "warning", "Task creation failed due to an internal error.")
        return {"success": False, "message": "Unable to create task due to an internal error."}


@mcp.tool()
def list_tasks(status: str = "all") -> dict:
    """
    Retrieve tasks from Supabase.

    Status: all, pending, in_progress, completed.
    """
    allowed_statuses = ("all", "pending", "in_progress", "completed")
    if status not in allowed_statuses:
        return {"success": False, "message": "Invalid task status."}

    try:
        with engine.connect() as connection:
            if status == "all":
                result = connection.execute(
                    text("""
                        SELECT id, title, description, due_at, priority, status, created_at, updated_at
                        FROM tasks
                        ORDER BY due_at ASC
                    """)
                )
            else:
                result = connection.execute(
                    text("""
                        SELECT id, title, description, due_at, priority, status, created_at, updated_at
                        FROM tasks
                        WHERE status = :status
                        ORDER BY due_at ASC
                    """),
                    {"status": status},
                )
            tasks = result.mappings().all()

        return {
            "success": True,
            "total_tasks": len(tasks),
            "tasks": [format_task(dict(task)) for task in tasks],
        }
    except Exception as error:
        logger.warning("list_tasks failed: %s", type(error).__name__)
        return {"success": False, "message": "Unable to retrieve tasks."}


@mcp.tool()
async def update_task(
    task_id: str,
    title: str | None = None,
    description: str | None = None,
    due_at: str | None = None,
    priority: str | None = None,
    status: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Update a task and synchronize its Calendar event and email reminder.
    Only supplied fields will be updated.
    """
    try:
        updates = {
            key: value
            for key, value in {
                "title": title,
                "description": description,
                "due_at": due_at,
                "priority": priority,
                "status": status,
            }.items()
            if value is not None
        }
        if not updates:
            return {"success": False, "message": "No fields provided to update."}
        if "title" in updates:
            if not updates["title"].strip():
                return {"success": False, "message": "Task title cannot be empty."}
            updates["title"] = updates["title"].strip()
        if "priority" in updates and updates["priority"] not in ("low", "medium", "high"):
            return {"success": False, "message": "Invalid priority."}
        if "status" in updates and updates["status"] not in ("pending", "in_progress", "completed"):
            return {"success": False, "message": "Invalid status."}
        if "due_at" in updates:
            updates["due_at"] = convert_to_ist(updates["due_at"])

        await _notify_progress(ctx, 1, 3, "Updating task in Supabase")
        await _notify_log(ctx, "info", f"Updating task {task_id}")
        result = workflow_update_task(UUID(task_id), updates)
        await _notify_progress(ctx, 2, 3, "Synchronizing Calendar event and reminders")
        if result.get("task"):
            result["task"] = format_task(result["task"])
            await _notify_resource_change(
                ctx,
                [
                    "taskpulse://tasks",
                    "taskpulse://tasks/upcoming",
                    "taskpulse://productivity/summary",
                    f"taskpulse://tasks/{task_id}",
                ],
            )
        await _notify_progress(ctx, 3, 3, "Task update workflow completed")
        return result
    except ValueError as error:
        return {"success": False, "message": str(error)}
    except Exception as error:
        logger.warning("update_task failed: %s", type(error).__name__)
        return {"success": False, "message": "Unable to update task."}


@mcp.tool()
async def complete_task(task_id: str, ctx: Context | None = None) -> dict:
    """
    Mark an existing task as completed
    and cancel its pending email reminders.
    """
    try:
        await _notify_progress(ctx, 1, 2, "Marking task completed and cancelling pending reminders")
        await _notify_log(ctx, "info", f"Completing task {task_id}")
        result = workflow_complete_task(UUID(task_id))
        if result.get("task"):
            result["task"] = format_task(result["task"])
            await _notify_resource_change(
                ctx,
                [
                    "taskpulse://tasks",
                    "taskpulse://tasks/upcoming",
                    "taskpulse://productivity/summary",
                    f"taskpulse://tasks/{task_id}",
                ],
            )
        await _notify_progress(ctx, 2, 2, "Task completed")
        return result
    except ValueError:
        return {"success": False, "message": "Invalid task_id UUID format."}
    except Exception as error:
        logger.warning("complete_task failed: %s", type(error).__name__)
        return {"success": False, "message": "Unable to complete task."}


@mcp.tool()
async def delete_task(task_id: str, ctx: Context | None = None) -> dict:
    """
    Delete a task and its linked Calendar event.
    """
    try:
        await _notify_progress(ctx, 1, 2, "Deleting linked Calendar event and task records")
        await _notify_log(ctx, "info", f"Deleting task {task_id}")
        result = workflow_delete_task(UUID(task_id))
        if result.get("success"):
            await _notify_resource_change(
                ctx,
                [
                    "taskpulse://tasks",
                    "taskpulse://tasks/upcoming",
                    "taskpulse://productivity/summary",
                    f"taskpulse://tasks/{task_id}",
                ],
            )
        await _notify_progress(ctx, 2, 2, "Task deletion completed")
        return result
    except ValueError:
        return {"success": False, "message": "Invalid task_id UUID format."}
    except Exception as error:
        logger.warning("delete_task failed: %s", type(error).__name__)
        return {"success": False, "message": "Unable to delete task."}


@mcp.tool()
async def create_calendar_event(
    title: str,
    start_time: str,
    end_time: str,
    description: str = "",
    ctx: Context | None = None,
) -> dict:
    """
    Create a standalone Google Calendar event.
    """
    await _notify_progress(ctx, 1, 2, "Creating Google Calendar event")
    res = create_event(
        summary=title,
        start_time=start_time,
        end_time=end_time,
        description=description,
    )
    if res.get("success"):
        await _notify_log(ctx, "info", f"Created Calendar event: {title}")
        await _notify_resource_change(ctx, ["taskpulse://calendar/events"])
    await _notify_progress(ctx, 2, 2, "Calendar event creation finished")
    return res


@mcp.tool()
def list_calendar_events(max_results: int = 20) -> dict:
    """
    List upcoming Google Calendar events.
    """
    return list_events(max_results=max_results)


@mcp.tool()
async def update_calendar_event(
    event_id: str,
    title: str | None = None,
    description: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Update a standalone Google Calendar event.
    """
    await _notify_progress(ctx, 1, 2, "Updating Google Calendar event")
    res = update_event(
        event_id=event_id,
        summary=title,
        description=description,
        start_time=start_time,
        end_time=end_time,
    )
    if res.get("success"):
        await _notify_log(ctx, "info", f"Updated Calendar event {event_id}")
        await _notify_resource_change(
            ctx,
            ["taskpulse://calendar/events", f"taskpulse://calendar/events/{event_id}"],
        )
    await _notify_progress(ctx, 2, 2, "Calendar event update finished")
    return res


@mcp.tool()
async def delete_calendar_event(event_id: str, ctx: Context | None = None) -> dict:
    """
    Delete a standalone Google Calendar event.
    """
    await _notify_progress(ctx, 1, 2, "Deleting Google Calendar event")
    res = delete_event(event_id)
    if res.get("success"):
        await _notify_log(ctx, "info", f"Deleted Calendar event {event_id}")
        await _notify_resource_change(
            ctx,
            ["taskpulse://calendar/events", f"taskpulse://calendar/events/{event_id}"],
        )
    await _notify_progress(ctx, 2, 2, "Calendar event deletion finished")
    return res


# ==========================================
# MCP RESOURCES (STATIC URIS)
# ==========================================


@mcp.resource(
    "taskpulse://tasks",
    name="tasks_list",
    title="All TASKPULSE Tasks",
    description="Complete live list of all tasks stored in Supabase, normalized to Asia/Kolkata (IST).",
    mime_type="application/json",
)
def resource_all_tasks() -> str:
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("""
                    SELECT id, title, description, due_at, priority, status, created_at, updated_at
                    FROM tasks
                    ORDER BY due_at ASC
                """)
            )
            .mappings()
            .all()
        )
    tasks = [format_task(dict(row)) for row in rows]
    return json.dumps(
        {
            "resource": "taskpulse://tasks",
            "timezone": "Asia/Kolkata",
            "total_tasks": len(tasks),
            "tasks": tasks,
        },
        indent=2,
    )


@mcp.resource(
    "taskpulse://tasks/upcoming",
    name="upcoming_tasks",
    title="Upcoming Active Tasks",
    description="Live non-completed tasks due at or after the current IST timestamp, plus active overdue count.",
    mime_type="application/json",
)
def resource_upcoming_tasks() -> str:
    now_ist = datetime.now(IST)
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("""
                    SELECT id, title, description, due_at, priority, status, created_at, updated_at
                    FROM tasks
                    WHERE status != 'completed'
                    ORDER BY due_at ASC
                """)
            )
            .mappings()
            .all()
        )
    upcoming = []
    overdue_count = 0
    for row in rows:
        item = format_task(dict(row))
        due = row["due_at"]
        if due.tzinfo is None:
            due = due.replace(tzinfo=IST)
        else:
            due = due.astimezone(IST)
        if due >= now_ist:
            upcoming.append(item)
        else:
            overdue_count += 1

    return json.dumps(
        {
            "resource": "taskpulse://tasks/upcoming",
            "as_of": now_ist.isoformat(),
            "upcoming_count": len(upcoming),
            "overdue_count": overdue_count,
            "tasks": upcoming,
        },
        indent=2,
    )


@mcp.resource(
    "taskpulse://calendar/events",
    name="calendar_events",
    title="Google Calendar Events",
    description="Live upcoming Google Calendar events enriched with linked TASKPULSE Supabase task metadata.",
    mime_type="application/json",
)
def resource_calendar_events() -> str:
    cal_res = list_events(max_results=50)
    if not cal_res.get("success"):
        return json.dumps(
            {
                "resource": "taskpulse://calendar/events",
                "success": False,
                "message": cal_res.get("message", "Calendar unavailable."),
                "events": [],
            },
            indent=2,
        )

    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("""
                    SELECT ce.task_id, ce.google_event_id, ce.event_status, t.title AS task_title
                    FROM calendar_events ce
                    LEFT JOIN tasks t ON t.id = ce.task_id
                """)
            )
            .mappings()
            .all()
        )
    linked = {r["google_event_id"]: dict(r) for r in rows if r["google_event_id"]}
    events = []
    for ev in cal_res.get("events", []):
        rel = linked.get(ev.get("event_id"), {})
        events.append(
            {
                **ev,
                "task_id": str(rel["task_id"]) if rel.get("task_id") else None,
                "task_title": rel.get("task_title"),
                "event_status": rel.get("event_status", "external"),
            }
        )
    return json.dumps(
        {
            "resource": "taskpulse://calendar/events",
            "success": True,
            "count": len(events),
            "events": events,
        },
        indent=2,
    )


@mcp.resource(
    "taskpulse://productivity/summary",
    name="productivity_summary",
    title="TASKPULSE Productivity Summary",
    description="Live productivity analytics computed from Supabase tasks and reminders tables.",
    mime_type="application/json",
)
def resource_productivity_summary() -> str:
    now_ist = datetime.now(IST)
    with engine.connect() as connection:
        task_rows = (
            connection.execute(
                text("SELECT status, priority, due_at FROM tasks")
            )
            .mappings()
            .all()
        )
        rem_rows = (
            connection.execute(
                text("SELECT sent_status, COUNT(*) AS cnt FROM reminders GROUP BY sent_status")
            )
            .mappings()
            .all()
        )

    counts = {
        "total_tasks": len(task_rows),
        "completed_tasks": 0,
        "pending_tasks": 0,
        "in_progress_tasks": 0,
        "overdue_tasks": 0,
        "upcoming_tasks": 0,
        "priority": {"high": 0, "medium": 0, "low": 0},
    }
    for row in task_rows:
        st_val = str(row["status"] or "pending")
        pr_val = str(row["priority"] or "medium")
        if st_val == "completed":
            counts["completed_tasks"] += 1
        elif st_val == "in_progress":
            counts["in_progress_tasks"] += 1
        else:
            counts["pending_tasks"] += 1
        if pr_val in counts["priority"]:
            counts["priority"][pr_val] += 1

        due = row["due_at"]
        due_ist = due.replace(tzinfo=IST) if due.tzinfo is None else due.astimezone(IST)
        if st_val != "completed":
            if due_ist < now_ist:
                counts["overdue_tasks"] += 1
            else:
                counts["upcoming_tasks"] += 1

    total = counts["total_tasks"]
    counts["completion_rate_percent"] = round((counts["completed_tasks"] / total) * 100) if total else 0
    counts["reminders"] = {str(r["sent_status"]): int(r["cnt"]) for r in rem_rows}
    counts["as_of"] = now_ist.isoformat()
    counts["resource"] = "taskpulse://productivity/summary"
    return json.dumps(counts, indent=2)


# ==========================================
# MCP RESOURCE TEMPLATES (DYNAMIC URIS)
# ==========================================


@mcp.resource(
    "taskpulse://tasks/{task_id}",
    name="task_by_id",
    title="Individual Task Details",
    description="Retrieve a single TASKPULSE task from Supabase by UUID, including linked Calendar and reminder state.",
    mime_type="application/json",
)
def resource_task_by_id(task_id: str) -> str:
    try:
        parsed_id = str(UUID(task_id))
    except ValueError:
        return json.dumps({"success": False, "message": "Invalid task_id UUID format."}, indent=2)

    with engine.connect() as connection:
        task = (
            connection.execute(
                text("""
                    SELECT id, title, description, due_at, priority, status, created_at, updated_at
                    FROM tasks
                    WHERE id = :task_id
                """),
                {"task_id": parsed_id},
            )
            .mappings()
            .first()
        )
        if task is None:
            return json.dumps({"success": False, "message": "Task not found.", "task_id": parsed_id}, indent=2)

        cal = (
            connection.execute(
                text("SELECT google_event_id, event_status FROM calendar_events WHERE task_id = :task_id"),
                {"task_id": parsed_id},
            )
            .mappings()
            .first()
        )
        rems = (
            connection.execute(
                text("""
                    SELECT id, reminder_time, sent_status, sent_at
                    FROM reminders
                    WHERE task_id = :task_id
                    ORDER BY reminder_time ASC
                """),
                {"task_id": parsed_id},
            )
            .mappings()
            .all()
        )

    return json.dumps(
        {
            "success": True,
            "resource": f"taskpulse://tasks/{parsed_id}",
            "task": format_task(dict(task)),
            "calendar_link": dict(cal) if cal else None,
            "reminders": [
                {
                    "id": str(r["id"]),
                    "reminder_time": _to_ist_iso(r["reminder_time"]),
                    "sent_status": r["sent_status"],
                    "sent_at": _to_ist_iso(r["sent_at"]),
                }
                for r in rems
            ],
        },
        indent=2,
    )


@mcp.resource(
    "taskpulse://calendar/events/{event_id}",
    name="calendar_event_by_id",
    title="Individual Calendar Event Details",
    description="Retrieve a single Google Calendar event by event_id along with any linked TASKPULSE task.",
    mime_type="application/json",
)
def resource_calendar_event_by_id(event_id: str) -> str:
    ev_res = get_event(event_id)
    if not ev_res.get("success"):
        return json.dumps(
            {
                "success": False,
                "resource": f"taskpulse://calendar/events/{event_id}",
                "message": ev_res.get("message", "Event not found."),
            },
            indent=2,
        )

    with engine.connect() as connection:
        linked = (
            connection.execute(
                text("""
                    SELECT ce.task_id, ce.event_status, t.title AS task_title, t.status AS task_status
                    FROM calendar_events ce
                    LEFT JOIN tasks t ON t.id = ce.task_id
                    WHERE ce.google_event_id = :event_id
                """),
                {"event_id": event_id},
            )
            .mappings()
            .first()
        )

    return json.dumps(
        {
            "success": True,
            "resource": f"taskpulse://calendar/events/{event_id}",
            "event": ev_res["event"],
            "linked_task": {
                "task_id": str(linked["task_id"]),
                "task_title": linked["task_title"],
                "task_status": linked["task_status"],
                "event_status": linked["event_status"],
            }
            if linked
            else None,
        },
        indent=2,
    )


# ==========================================
# MCP PROMPTS (5 REUSABLE WORKFLOW PROMPTS)
# ==========================================


@mcp.prompt(
    name="daily_productivity_planning",
    title="Daily Productivity Planning",
    description="Create a focused IST time-blocked daily plan from live tasks and Google Calendar events.",
)
def prompt_daily_productivity_planning(focus_date: str) -> list[base.Message]:
    return [
        base.UserMessage(
            f"Build a practical, time-blocked daily productivity plan for {focus_date} (Asia/Kolkata IST). "
            "Review my upcoming and overdue tasks using `list_tasks` (or `taskpulse://tasks/upcoming`), "
            "check my schedule via `list_calendar_events` (or `taskpulse://calendar/events`), "
            "highlight top 3 priorities, warn about deadline conflicts, and suggest concrete focus blocks."
        ),
        base.AssistantMessage(
            "I will inspect your live tasks and Google Calendar events for that date in IST, identify high-priority and overdue items, and organize a conflict-free focus schedule."
        ),
    ]


@mcp.prompt(
    name="weekly_task_review",
    title="Weekly Task Review",
    description="Conduct a structured weekly review of completed achievements, carryover tasks, and next-week goals.",
)
def prompt_weekly_task_review(week_label: str) -> list[base.Message]:
    return [
        base.UserMessage(
            f"Perform a comprehensive weekly task review for {week_label}. "
            "Fetch all tasks using `list_tasks` (and inspect `taskpulse://productivity/summary`), "
            "summarize completed tasks, diagnose pending/overdue carryovers, and recommend schedule or priority adjustments."
        ),
        base.AssistantMessage(
            "I will gather your complete Supabase task history and productivity summary, review completed milestones and bottlenecks, and propose concrete next steps."
        ),
    ]


@mcp.prompt(
    name="task_prioritization",
    title="Task Prioritization",
    description="Rank active tasks by urgency, deadline proximity, and stated goal context, with actionable updates.",
)
def prompt_task_prioritization(focus_goal: str) -> list[base.Message]:
    return [
        base.UserMessage(
            f"Prioritize my active tasks aligned with this goal: '{focus_goal}'. "
            "Retrieve pending and in-progress tasks via `list_tasks`, evaluate IST deadlines against priority levels "
            "(high, medium, low), recommend a clear execution order, and ask whether I want `update_task` applied for any priority changes."
        ),
        base.AssistantMessage(
            "I will inspect your active tasks, evaluate deadlines and alignment with your goal, present a ranked plan, and confirm before applying priority updates."
        ),
    ]


@mcp.prompt(
    name="overdue_task_analysis",
    title="Overdue Task Analysis",
    description="Audit overdue tasks, uncover scheduling bottlenecks, and propose realistic recovery deadlines.",
)
def prompt_overdue_task_analysis(action_horizon: str) -> list[base.Message]:
    return [
        base.UserMessage(
            f"Analyze all currently overdue tasks and build a recovery plan over {action_horizon}. "
            "Call `list_tasks` and `list_calendar_events` to see free slots, group overdue items by urgency, "
            "and recommend which tasks to reschedule (`update_task`), complete (`complete_task`), or drop (asking confirmation before `delete_task`)."
        ),
        base.AssistantMessage(
            "I will inspect your overdue tasks against your upcoming Google Calendar availability and propose a realistic recovery plan."
        ),
    ]


@mcp.prompt(
    name="meeting_preparation",
    title="Meeting Preparation",
    description="Prepare an agenda, related task checklist, and action items for an upcoming meeting.",
)
def prompt_meeting_preparation(meeting_topic: str) -> list[base.Message]:
    return [
        base.UserMessage(
            f"Help me prepare for the meeting on '{meeting_topic}'. "
            "Check `list_calendar_events` for matching calendar details and `list_tasks` for related tasks/deadlines, "
            "then produce a concise meeting brief with key talking points, open blockers, and follow-up actions."
        ),
        base.AssistantMessage(
            "I will match your meeting in Google Calendar and cross-reference related tasks in Supabase to build a structured preparation brief."
        ),
    ]


# ==========================================
# MCP SAMPLING (SERVER -> CLIENT AI REQUEST)
# ==========================================


@mcp.tool()
async def request_ai_sampling(
    prompt: str,
    include_task_context: bool = True,
    max_tokens: int = 512,
    ctx: Context | None = None,
) -> dict:
    """
    Request an AI-generated response from the connected MCP client via MCP Sampling
    (sampling/createMessage) using live TASKPULSE Supabase context.
    """
    if not prompt or not prompt.strip():
        return {"success": False, "message": "Sampling prompt cannot be empty."}
    if not 64 <= max_tokens <= 2048:
        return {"success": False, "message": "max_tokens must be between 64 and 2048."}
    if ctx is None:
        return {"success": False, "message": "Active MCP session context is required for sampling."}

    context_block = ""
    if include_task_context:
        try:
            with engine.connect() as connection:
                rows = (
                    connection.execute(
                        text("""
                            SELECT id, title, due_at, priority, status
                            FROM tasks
                            ORDER BY due_at ASC
                            LIMIT 20
                        """)
                    )
                    .mappings()
                    .all()
                )
            formatted = [
                {
                    "id": str(r["id"]),
                    "title": r["title"],
                    "due_at_ist": _to_ist_iso(r["due_at"]),
                    "priority": r["priority"],
                    "status": r["status"],
                }
                for r in rows
            ]
            context_block = f"\n\nLive Supabase Tasks (IST):\n{json.dumps(formatted, indent=2)}"
        except Exception as exc:
            logger.warning("Failed to gather sampling context: %s", type(exc).__name__)

    composed_prompt = f"{prompt.strip()}{context_block}"
    await _notify_progress(ctx, 1, 2, "Sending MCP sampling/createMessage request to client")
    await _notify_log(ctx, "info", "Requesting AI generation via MCP Sampling")

    try:
        sampling_result = await ctx.session.create_message(
            messages=[
                mcp_types.SamplingMessage(
                    role="user",
                    content=mcp_types.TextContent(type="text", text=composed_prompt),
                )
            ],
            max_tokens=max_tokens,
            system_prompt=(
                "You are TASKPULSE's analytical assistant. Base your analysis strictly on the provided live task records in Asia/Kolkata (IST)."
            ),
            include_context="thisServer",
            temperature=0.2,
        )
        content_obj = sampling_result.content
        reply_text = getattr(content_obj, "text", str(content_obj))
        await _notify_progress(ctx, 2, 2, "MCP Sampling response received")
        return {
            "success": True,
            "model": sampling_result.model,
            "stop_reason": sampling_result.stopReason,
            "response": reply_text,
        }
    except McpError as exc:
        await _notify_log(ctx, "warning", f"MCP sampling declined or unsupported: {exc}")
        return {
            "success": False,
            "declined": True,
            "message": str(exc),
        }
    except Exception as exc:
        logger.warning("MCP sampling failed: %s", type(exc).__name__)
        return {
            "success": False,
            "message": f"Sampling request failed: {type(exc).__name__}",
        }


# ==========================================
# MCP ELICITATION (INTERACTIVE USER INPUT)
# ==========================================


class SensitiveConfirmationSchema(BaseModel):
    confirm: bool = Field(description="Confirm permanent execution (true/false)")
    reason: str = Field(default="", description="Optional reason for confirmation")


@mcp.tool()
async def elicit_create_task(
    title: str = "",
    due_at: str = "",
    priority: str = "medium",
    description: str = "",
    ctx: Context | None = None,
) -> dict:
    """
    Create a task using MCP Elicitation to request any missing or invalid task details
    from the user before saving to Supabase and syncing integrations.
    """
    if ctx is None:
        return {"success": False, "message": "Active MCP session context is required for elicitation."}

    clean_title = (title or "").strip()
    clean_due = (due_at or "").strip()
    clean_priority = (priority or "medium").strip().lower()
    clean_desc = (description or "").strip()

    missing_fields: dict = {}
    if not clean_title:
        missing_fields["title"] = (str, Field(description="Task title (required)"))
    due_valid = False
    if clean_due:
        try:
            convert_to_ist(clean_due)
            due_valid = True
        except ValueError:
            due_valid = False
    if not clean_due or not due_valid:
        missing_fields["due_at"] = (str, Field(description="Task due date & time in YYYY-MM-DD HH:MM (IST)"))
    if clean_priority not in ("low", "medium", "high"):
        missing_fields["priority"] = (str, Field(default="medium", description="Task priority: low, medium, or high"))

    if missing_fields:
        if not clean_desc:
            missing_fields["description"] = (str, Field(default="", description="Optional task description"))
        DynamicTaskSchema = create_model("MissingTaskDetails", **missing_fields)
        await _notify_log(ctx, "info", f"Eliciting missing task fields: {list(missing_fields.keys())}")
        try:
            elicit_res = await ctx.elicit(
                "Please provide the missing TASKPULSE task details (dates in YYYY-MM-DD HH:MM IST):",
                DynamicTaskSchema,
            )
        except McpError as exc:
            return {"success": False, "message": f"Client elicitation failed: {exc}"}

        if elicit_res.action != "accept":
            return {
                "success": False,
                "action": elicit_res.action,
                "message": f"Task creation {elicit_res.action}ed by user.",
            }
        data = elicit_res.data
        if hasattr(data, "title") and getattr(data, "title", None) is not None:
            clean_title = str(data.title).strip()
        if hasattr(data, "due_at") and getattr(data, "due_at", None) is not None:
            clean_due = str(data.due_at).strip()
        if hasattr(data, "priority") and getattr(data, "priority", None) is not None:
            clean_priority = str(data.priority).strip().lower()
        if hasattr(data, "description") and getattr(data, "description", None) is not None:
            clean_desc = str(data.description).strip()

    if not clean_title:
        return {"success": False, "message": "Task title cannot be empty after elicitation."}
    if clean_priority not in ("low", "medium", "high"):
        return {"success": False, "message": "Priority must be low, medium, or high."}

    try:
        due_ist = convert_to_ist(clean_due)
    except ValueError as err:
        return {"success": False, "message": str(err)}

    result = workflow_create_task(clean_title, clean_desc, due_ist, clean_priority)
    if result.get("task"):
        result["task"] = format_task(result["task"])
        await _notify_resource_change(
            ctx,
            [
                "taskpulse://tasks",
                "taskpulse://tasks/upcoming",
                "taskpulse://productivity/summary",
                f"taskpulse://tasks/{result['task']['id']}",
            ],
        )
    return result


@mcp.tool()
async def elicit_create_calendar_event(
    title: str = "",
    start_time: str = "",
    end_time: str = "",
    description: str = "",
    ctx: Context | None = None,
) -> dict:
    """
    Create a Google Calendar event using MCP Elicitation to collect missing
    title or start/end time information from the user.
    """
    if ctx is None:
        return {"success": False, "message": "Active MCP session context is required for elicitation."}

    clean_title = (title or "").strip()
    clean_start = (start_time or "").strip()
    clean_end = (end_time or "").strip()
    clean_desc = (description or "").strip()

    missing_fields: dict = {}
    if not clean_title:
        missing_fields["title"] = (str, Field(description="Calendar event title (required)"))
    start_ok = False
    if clean_start:
        try:
            convert_to_ist(clean_start)
            start_ok = True
        except ValueError:
            start_ok = False
    if not clean_start or not start_ok:
        missing_fields["start_time"] = (str, Field(description="Event start time in YYYY-MM-DD HH:MM (IST)"))
    end_ok = False
    if clean_end:
        try:
            convert_to_ist(clean_end)
            end_ok = True
        except ValueError:
            end_ok = False
    if not clean_end or not end_ok:
        missing_fields["end_time"] = (str, Field(description="Event end time in YYYY-MM-DD HH:MM (IST)"))

    if missing_fields:
        if not clean_desc:
            missing_fields["description"] = (str, Field(default="", description="Optional event description"))
        DynamicEventSchema = create_model("MissingCalendarEventDetails", **missing_fields)
        await _notify_log(ctx, "info", f"Eliciting missing calendar event fields: {list(missing_fields.keys())}")
        try:
            elicit_res = await ctx.elicit(
                "Please provide the missing Google Calendar event details (YYYY-MM-DD HH:MM IST):",
                DynamicEventSchema,
            )
        except McpError as exc:
            return {"success": False, "message": f"Client elicitation failed: {exc}"}

        if elicit_res.action != "accept":
            return {
                "success": False,
                "action": elicit_res.action,
                "message": f"Calendar event creation {elicit_res.action}ed by user.",
            }
        data = elicit_res.data
        if hasattr(data, "title") and getattr(data, "title", None) is not None:
            clean_title = str(data.title).strip()
        if hasattr(data, "start_time") and getattr(data, "start_time", None) is not None:
            clean_start = str(data.start_time).strip()
        if hasattr(data, "end_time") and getattr(data, "end_time", None) is not None:
            clean_end = str(data.end_time).strip()
        if hasattr(data, "description") and getattr(data, "description", None) is not None:
            clean_desc = str(data.description).strip()

    if not clean_title:
        return {"success": False, "message": "Event title cannot be empty."}
    try:
        start_ist = convert_to_ist(clean_start)
        end_ist = convert_to_ist(clean_end)
    except ValueError as err:
        return {"success": False, "message": str(err)}
    if end_ist <= start_ist:
        return {"success": False, "message": "Event end time must be after start time."}

    res = create_event(summary=clean_title, start_time=start_ist, end_time=end_ist, description=clean_desc)
    if res.get("success"):
        await _notify_resource_change(ctx, ["taskpulse://calendar/events"])
    return res


@mcp.tool()
async def elicit_sensitive_action(
    action: str,
    target_id: str,
    ctx: Context | None = None,
) -> dict:
    """
    Request explicit MCP Elicitation confirmation before executing a sensitive
    operation ('delete_task' or 'delete_calendar_event').
    """
    if ctx is None:
        return {"success": False, "message": "Active MCP session context is required for elicitation."}
    if action not in ("delete_task", "delete_calendar_event"):
        return {"success": False, "message": "Unsupported sensitive action. Use 'delete_task' or 'delete_calendar_event'."}

    target_label = target_id
    if action == "delete_task":
        try:
            parsed_uuid = UUID(target_id)
        except ValueError:
            return {"success": False, "message": "Invalid task_id UUID format."}
        with engine.connect() as connection:
            row = (
                connection.execute(text("SELECT title FROM tasks WHERE id = :tid"), {"tid": str(parsed_uuid)})
                .mappings()
                .first()
            )
        if row is None:
            return {"success": False, "message": "Task not found."}
        target_label = f"task '{row['title']}' ({parsed_uuid})"
    else:
        ev = get_event(target_id)
        if ev.get("success"):
            target_label = f"calendar event '{ev['event']['title']}' ({target_id})"

    try:
        elicit_res = await ctx.elicit(
            f"Confirm permanent {action.replace('_', ' ')} for {target_label}?",
            SensitiveConfirmationSchema,
        )
    except McpError as exc:
        return {"success": False, "message": f"Confirmation elicitation failed: {exc}"}

    if elicit_res.action != "accept" or not elicit_res.data.confirm:
        return {
            "success": False,
            "confirmed": False,
            "action": elicit_res.action,
            "message": f"Sensitive operation '{action}' was cancelled or not confirmed.",
        }

    if action == "delete_task":
        res = workflow_delete_task(UUID(target_id))
        if res.get("success"):
            await _notify_resource_change(
                ctx,
                [
                    "taskpulse://tasks",
                    "taskpulse://tasks/upcoming",
                    "taskpulse://productivity/summary",
                    f"taskpulse://tasks/{target_id}",
                ],
            )
        return {**res, "confirmed": True}

    res = delete_event(target_id)
    if res.get("success"):
        await _notify_resource_change(
            ctx,
            ["taskpulse://calendar/events", f"taskpulse://calendar/events/{target_id}"],
        )
    return {**res, "confirmed": True}


def _run_server():
    parser = argparse.ArgumentParser(description="TASKPULSE MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default=os.getenv("MCP_TRANSPORT", "stdio"),
        help="MCP transport mode (default: stdio)",
    )
    parser.add_argument("--host", default=os.getenv("MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MCP_PORT", "8001")))
    args, _ = parser.parse_known_args()

    if args.transport == "streamable-http":
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    _run_server()
