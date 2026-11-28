import json
import logging
from datetime import timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import text

from database.db import engine
from services.calendar_service import create_event, delete_event, update_event
from services.reminder_service import schedule_task_reminder

logger = logging.getLogger("taskpulse.workflow")


def _json_default(value: Any) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _log_activity(connection, task_id: str | None, action: str, details: dict[str, Any]) -> None:
    connection.execute(
        text("""
            INSERT INTO activity_logs (task_id, action, details)
            VALUES (:task_id, :action, CAST(:details AS jsonb))
        """),
        {
            "task_id": task_id,
            "action": action,
            "details": json.dumps(details, default=_json_default),
        },
    )


def _ensure_aware_due(due_at):
    if due_at.tzinfo is None:
        return due_at.replace(tzinfo=timezone.utc)
    return due_at


def _sync_calendar(task: dict[str, Any], *, force_update: bool = True) -> dict[str, Any]:
    due_at = _ensure_aware_due(task["due_at"])
    start_time = due_at - timedelta(hours=1)
    end_time = due_at

    with engine.connect() as connection:
        record = (
            connection.execute(
                text("SELECT google_event_id FROM calendar_events WHERE task_id = :task_id"),
                {"task_id": str(task["id"])},
            )
            .mappings()
            .one_or_none()
        )

    if record and record["google_event_id"]:
        if not force_update:
            return {"success": True, "message": "Calendar event already synchronized.", "event_id": record["google_event_id"]}
        updated = update_event(
            event_id=record["google_event_id"],
            summary=task["title"],
            description=task["description"] or "",
            start_time=start_time,
            end_time=end_time,
        )
        if updated.get("success") or updated.get("error_code") != 404:
            return updated
        # Self-heal if the remote Google Calendar event was manually removed.

    result = create_event(
        summary=task["title"],
        description=task["description"] or "",
        start_time=start_time,
        end_time=end_time,
    )
    if not result.get("success"):
        return result

    try:
        with engine.begin() as connection:
            connection.execute(
                text("""
                    INSERT INTO calendar_events (task_id, google_event_id, event_status)
                    VALUES (:task_id, :event_id, 'created')
                    ON CONFLICT (task_id)
                    DO UPDATE SET google_event_id = EXCLUDED.google_event_id,
                                  event_status = 'created'
                """),
                {"task_id": str(task["id"]), "event_id": result["event_id"]},
            )
    except Exception as error:
        logger.warning("Failed to persist calendar_events mapping: %s", type(error).__name__)
        delete_event(result["event_id"])
        return {"success": False, "message": "Calendar event could not be saved."}
    return result


def _sync_reminder(task: dict[str, Any], *, reschedule: bool = True) -> dict[str, Any]:
    task_id = str(task["id"])
    if task["status"] == "completed":
        with engine.begin() as connection:
            connection.execute(
                text("""
                    UPDATE reminders
                    SET sent_status = 'cancelled'
                    WHERE task_id = :task_id AND sent_status = 'pending'
                """),
                {"task_id": task_id},
            )
        return {"success": True, "scheduled": False, "message": "Pending reminders cancelled."}

    if reschedule:
        with engine.begin() as connection:
            connection.execute(
                text("""
                    UPDATE reminders
                    SET sent_status = 'cancelled'
                    WHERE task_id = :task_id AND sent_status = 'pending'
                """),
                {"task_id": task_id},
            )
    return schedule_task_reminder(task_id)


def create_task(title: str, description: str | None, due_at, priority: str) -> dict[str, Any]:
    with engine.begin() as connection:
        duplicate = (
            connection.execute(
                text("""
                    SELECT id, title, description, due_at, priority, status
                    FROM tasks
                    WHERE LOWER(title) = LOWER(:title)
                      AND due_at = :due_at
                      AND status != 'completed'
                    LIMIT 1
                """),
                {"title": title, "due_at": due_at},
            )
            .mappings()
            .first()
        )
        if duplicate is not None:
            task = dict(duplicate)
            return {
                "success": True,
                "duplicate_prevented": True,
                "message": "An active task with this title and deadline already exists.",
                "task": {**task, "id": str(task["id"])},
                "calendar_synced": True,
                "reminder_scheduled": True,
            }

        task = (
            connection.execute(
                text("""
                    INSERT INTO tasks (title, description, due_at, priority)
                    VALUES (:title, :description, :due_at, :priority)
                    RETURNING id, title, description, due_at, priority, status
                """),
                {"title": title, "description": description, "due_at": due_at, "priority": priority},
            )
            .mappings()
            .one()
        )
        task = dict(task)
        _log_activity(connection, str(task["id"]), "task_created", {"title": title})

    calendar = _sync_calendar(task, force_update=True)
    reminder = _sync_reminder(task, reschedule=True)
    success = calendar.get("success") is True and reminder.get("success") is True
    return {
        "success": success,
        "message": "Task created successfully." if success else "Task was created, but one or more integrations failed.",
        "task": {**task, "id": str(task["id"])},
        "calendar": calendar,
        "reminder": reminder,
        "calendar_synced": calendar.get("success") is True,
        "reminder_scheduled": reminder.get("scheduled", reminder.get("success")) is True,
    }


def update_task(task_id: UUID, updates: dict[str, Any]) -> dict[str, Any]:
    clean_updates = {k: v for k, v in updates.items() if k in {"title", "description", "due_at", "priority", "status"}}
    if not clean_updates:
        return {"success": False, "message": "No valid fields provided to update.", "status_code": 400}

    set_clause = ", ".join(f"{column} = :{column}" for column in clean_updates)
    params = dict(clean_updates)
    params["task_id"] = str(task_id)

    with engine.begin() as connection:
        task = (
            connection.execute(
                text(f"""
                    UPDATE tasks
                    SET {set_clause}
                    WHERE id = :task_id
                    RETURNING id, title, description, due_at, priority, status
                """),
                params,
            )
            .mappings()
            .first()
        )
        if task is None:
            return {"success": False, "message": "Task not found.", "status_code": 404}
        task = dict(task)
        _log_activity(connection, str(task["id"]), "task_updated", clean_updates)

    calendar_changed = any(field in clean_updates for field in ("title", "description", "due_at"))
    due_changed = "due_at" in clean_updates or clean_updates.get("status") == "completed"
    calendar = _sync_calendar(task, force_update=calendar_changed)
    reminder = _sync_reminder(task, reschedule=due_changed)
    integrations_ok = calendar.get("success") is True and reminder.get("success") is True
    return {
        "success": integrations_ok,
        "message": "Task updated successfully." if integrations_ok else "Task was updated, but integration synchronization failed.",
        "task": {**task, "id": str(task["id"])},
        "calendar": calendar,
        "reminder": reminder,
        "calendar_synced": calendar.get("success") is True,
        "reminder_scheduled": reminder.get("scheduled", reminder.get("success")) is True,
    }


def complete_task(task_id: UUID) -> dict[str, Any]:
    with engine.begin() as connection:
        task = (
            connection.execute(
                text("""
                    UPDATE tasks SET status = 'completed'
                    WHERE id = :task_id
                    RETURNING id, title, description, due_at, priority, status
                """),
                {"task_id": str(task_id)},
            )
            .mappings()
            .first()
        )
        if task is None:
            return {"success": False, "message": "Task not found.", "status_code": 404}
        task = dict(task)
        connection.execute(
            text("""
                UPDATE reminders SET sent_status = 'cancelled'
                WHERE task_id = :task_id AND sent_status = 'pending'
            """),
            {"task_id": str(task_id)},
        )
        _log_activity(connection, str(task_id), "task_completed", {"title": task["title"]})

    return {
        "success": True,
        "message": "Task completed successfully.",
        "task": {**task, "id": str(task["id"])},
        "reminders_cancelled": True,
    }


def delete_task(task_id: UUID) -> dict[str, Any]:
    with engine.connect() as connection:
        task = (
            connection.execute(
                text("SELECT id, title FROM tasks WHERE id = :task_id"),
                {"task_id": str(task_id)},
            )
            .mappings()
            .first()
        )
        record = (
            connection.execute(
                text("SELECT google_event_id FROM calendar_events WHERE task_id = :task_id"),
                {"task_id": str(task_id)},
            )
            .mappings()
            .first()
        )
    if task is None:
        return {"success": False, "message": "Task not found.", "status_code": 404}

    if record and record["google_event_id"]:
        calendar = delete_event(record["google_event_id"])
        if not calendar.get("success") and calendar.get("error_code") != 404:
            return {
                "success": False,
                "message": "Calendar event deletion failed. Task was not deleted.",
                "calendar": calendar,
            }

    with engine.begin() as connection:
        reminders = (
            connection.execute(
                text("""
                    SELECT id, reminder_time, sent_status, sent_at
                    FROM reminders
                    WHERE task_id = :task_id
                """),
                {"task_id": str(task_id)},
            )
            .mappings()
            .all()
        )
        _log_activity(
            connection,
            None,
            "task_deleted",
            {
                "task_id": str(task_id),
                "title": task["title"],
                "calendar_event_id": record["google_event_id"] if record else None,
                "reminders": [
                    {
                        "id": str(reminder["id"]),
                        "reminder_time": reminder["reminder_time"].isoformat(),
                        "status": reminder["sent_status"],
                        "sent_at": reminder["sent_at"].isoformat() if reminder["sent_at"] else None,
                    }
                    for reminder in reminders
                ],
            },
        )
        connection.execute(
            text("UPDATE activity_logs SET task_id = NULL WHERE task_id = :task_id"),
            {"task_id": str(task_id)},
        )
        connection.execute(text("DELETE FROM reminders WHERE task_id = :task_id"), {"task_id": str(task_id)})
        connection.execute(text("DELETE FROM calendar_events WHERE task_id = :task_id"), {"task_id": str(task_id)})
        connection.execute(text("DELETE FROM tasks WHERE id = :task_id"), {"task_id": str(task_id)})

    return {
        "success": True,
        "message": "Task and linked integrations deleted successfully.",
        "deleted_task": {"id": str(task["id"]), "title": task["title"]},
    }
