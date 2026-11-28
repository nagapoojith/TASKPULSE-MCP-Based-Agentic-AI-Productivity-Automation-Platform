import json
import logging
import os
import signal
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from dotenv import load_dotenv
from sqlalchemy import text

from database.db import engine
from services.email_templates import classify_reminder_email_type, render_task_email
from services.gmail_service import send_email

logger = logging.getLogger("taskpulse.reminder")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

IST = ZoneInfo("Asia/Kolkata")
CHECK_INTERVAL_SECONDS = 60


def get_notification_email() -> str | None:
    return os.getenv("TASKPULSE_NOTIFICATION_EMAIL") or os.getenv("TASKFLOW_NOTIFICATION_EMAIL")


def get_reminder_hours() -> int:
    hours = int(os.getenv("TASKPULSE_REMINDER_HOURS", "24"))
    if not 1 <= hours <= 168:
        raise ValueError("TASKPULSE_REMINDER_HOURS must be between 1 and 168.")
    return hours


def get_heartbeat_path() -> Path:
    custom = os.getenv("TASKPULSE_HEARTBEAT_FILE")
    if custom:
        return Path(custom)
    return PROJECT_ROOT / ".taskpulse_worker_heartbeat.json"


def write_worker_heartbeat(status: str = "running") -> None:
    path = get_heartbeat_path()
    payload = {
        "pid": os.getpid(),
        "status": status,
        "interval_seconds": CHECK_INTERVAL_SECONDS,
        "last_heartbeat": datetime.now(timezone.utc).isoformat(),
    }
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(payload), encoding="utf-8")
    tmp_path.replace(path)


def check_reminder_worker_status() -> dict[str, str]:
    """Verify whether the standalone reminder worker has an active recent heartbeat."""
    path = get_heartbeat_path()
    if not path.exists():
        return {
            "status": "Stopped",
            "message": "No active reminder worker heartbeat found. Start the worker process to send scheduled emails.",
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        status = data.get("status", "unknown")
        last_raw = data.get("last_heartbeat")
        if status != "running" or not last_raw:
            return {
                "status": "Stopped",
                "message": "Reminder worker is currently stopped.",
            }
        last_dt = datetime.fromisoformat(last_raw)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - last_dt).total_seconds()
        interval = int(data.get("interval_seconds", CHECK_INTERVAL_SECONDS))
        if age_seconds <= max(interval * 2.5, 150):
            return {
                "status": "Connected",
                "message": f"Reminder worker heartbeat verified {int(age_seconds)}s ago.",
                "last_heartbeat": last_dt.astimezone(IST).isoformat(),
            }
        return {
            "status": "Disconnected",
            "message": f"Reminder worker heartbeat is stale ({int(age_seconds)}s old). Restart the worker.",
        }
    except Exception as exc:
        logger.warning("Failed to inspect worker heartbeat: %s", type(exc).__name__)
        return {
            "status": "Unknown",
            "message": "Could not read reminder worker heartbeat.",
        }


def schedule_task_reminder(task_id: str) -> dict:
    """Schedule a lead-time reminder for an active task without creating duplicates."""
    try:
        reminder_hours = get_reminder_hours()
        with engine.begin() as connection:
            task = (
                connection.execute(
                    text("SELECT id, title, due_at, status FROM tasks WHERE id = :task_id"),
                    {"task_id": task_id},
                )
                .mappings()
                .first()
            )
            if not task:
                return {"success": False, "message": "Task not found."}
            if task["status"] == "completed":
                return {"success": False, "message": "Completed tasks do not need reminders."}

            due_at = task["due_at"]
            if due_at.tzinfo is None:
                due_at = due_at.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if due_at <= now:
                return {
                    "success": True,
                    "scheduled": False,
                    "message": "The task deadline has passed; no reminder was scheduled.",
                }

            existing = connection.execute(
                text("""
                    SELECT reminder_time FROM reminders
                    WHERE task_id = :task_id AND sent_status = 'pending'
                    ORDER BY reminder_time DESC
                    LIMIT 1
                """),
                {"task_id": task_id},
            ).scalar_one_or_none()
            if existing is not None:
                return {
                    "success": True,
                    "scheduled": True,
                    "message": "A pending reminder already exists.",
                    "reminder_time": existing.isoformat(),
                }

            reminder_time = max(
                due_at - timedelta(hours=reminder_hours),
                now.replace(second=0, microsecond=0),
            )

            inserted = (
                connection.execute(
                    text("""
                        INSERT INTO reminders (task_id, reminder_time, sent_status)
                        VALUES (:task_id, :reminder_time, 'pending')
                        ON CONFLICT (task_id, reminder_time)
                        DO UPDATE SET
                            sent_status = 'pending',
                            sent_at = NULL
                        WHERE reminders.sent_status IN ('cancelled', 'failed')
                        RETURNING id, sent_status
                    """),
                    {"task_id": task_id, "reminder_time": reminder_time},
                )
                .mappings()
                .first()
            )
            if inserted is None:
                existing_status = connection.execute(
                    text("""
                        SELECT sent_status FROM reminders
                        WHERE task_id = :task_id AND reminder_time = :reminder_time
                    """),
                    {"task_id": task_id, "reminder_time": reminder_time},
                ).scalar_one_or_none()
                if existing_status != "pending":
                    return {
                        "success": False,
                        "message": "A reminder for this task deadline was already delivered.",
                    }

        ist_time = reminder_time.astimezone(IST).strftime("%Y-%m-%d %I:%M %p IST")
        return {
            "success": True,
            "scheduled": True,
            "message": f"Reminder scheduled for {ist_time}.",
            "reminder_time": reminder_time.isoformat(),
        }
    except Exception as error:
        logger.warning("schedule_task_reminder error: %s", type(error).__name__)
        return {"success": False, "message": "Unable to schedule reminder."}


def _is_postgresql(connection) -> bool:
    return connection.dialect.name.startswith("postgresql")


def send_task_notification_email(
    task: Mapping[str, Any],
    email_type: str | None = None,
    *,
    to_email: str | None = None,
    recipient_name: str | None = None,
    dashboard_url: str | None = None,
) -> dict[str, Any]:
    """Render and send a branded HTML notification email for a task using Gmail."""
    recipient = to_email or get_notification_email()
    if not recipient:
        return {"success": False, "error_type": "ValueError", "message": "TASKPULSE_NOTIFICATION_EMAIL is missing."}

    resolved_type = email_type or classify_reminder_email_type(task.get("due_at"), task.get("status"))
    rendered = render_task_email(
        task,
        email_type=resolved_type,
        dashboard_url=dashboard_url,
        recipient_name=recipient_name,
    )
    result = send_email(
        to_email=recipient,
        subject=rendered.subject,
        body=rendered.text_body,
        html_body=rendered.html_body,
        inline_images=rendered.inline_images,
    )
    return {**result, "email_type": rendered.email_type, "subject": rendered.subject}


def process_pending_reminders() -> dict[str, int]:
    """Send due pending reminders safely without violating DB status constraints."""
    notification_email = get_notification_email()
    summary = {"processed": 0, "sent": 0, "failed": 0}
    if not notification_email:
        logger.error("TASKPULSE_NOTIFICATION_EMAIL is missing.")
        return summary

    try:
        with engine.connect() as connection:
            due_reminders = (
                connection.execute(
                    text("""
                        SELECT
                            r.id AS reminder_id,
                            r.task_id,
                            r.reminder_time,
                            t.title,
                            t.description,
                            t.due_at,
                            t.priority,
                            t.status
                        FROM reminders r
                        JOIN tasks t ON t.id = r.task_id
                        WHERE r.sent_status = 'pending'
                          AND r.reminder_time <= :current_time
                          AND t.status IN ('pending', 'in_progress')
                        ORDER BY r.reminder_time ASC
                    """),
                    {"current_time": datetime.now(timezone.utc)},
                )
                .mappings()
                .all()
            )

        for reminder in due_reminders:
            reminder_id = str(reminder["reminder_id"])
            with engine.connect() as lock_conn:
                is_pg = _is_postgresql(lock_conn)
                if is_pg:
                    lock_acquired = bool(
                        lock_conn.execute(
                            text("SELECT pg_try_advisory_lock(hashtext(:rid))"),
                            {"rid": reminder_id},
                        ).scalar()
                    )
                    if not lock_acquired:
                        continue
                try:
                    with engine.connect() as check_conn:
                        current_status = check_conn.execute(
                            text("""
                                SELECT r.sent_status
                                FROM reminders r
                                JOIN tasks t ON t.id = r.task_id
                                WHERE r.id = :reminder_id
                                  AND t.status IN ('pending', 'in_progress')
                            """),
                            {"reminder_id": reminder["reminder_id"]},
                        ).scalar_one_or_none()
                    if current_status != "pending":
                        continue

                    result = send_task_notification_email(
                        reminder,
                        to_email=notification_email,
                    )
                    summary["processed"] += 1

                    with engine.begin() as write_conn:
                        if result.get("success"):
                            write_conn.execute(
                                text("""
                                    UPDATE reminders
                                    SET sent_status = 'sent', sent_at = :sent_at
                                    WHERE id = :reminder_id
                                """),
                                {
                                    "reminder_id": reminder["reminder_id"],
                                    "sent_at": datetime.now(timezone.utc),
                                },
                            )
                            action = "email_sent"
                            details = {
                                "reminder_id": reminder_id,
                                "title": reminder["title"],
                                "email_type": result.get("email_type"),
                            }
                            summary["sent"] += 1
                        else:
                            write_conn.execute(
                                text("""
                                    UPDATE reminders
                                    SET sent_status = 'failed'
                                    WHERE id = :reminder_id
                                """),
                                {"reminder_id": reminder["reminder_id"]},
                            )
                            action = "email_failed"
                            details = {
                                "reminder_id": reminder_id,
                                "title": reminder["title"],
                                "error": result.get("message", "Unknown delivery error"),
                            }
                            summary["failed"] += 1

                        write_conn.execute(
                            text("""
                                INSERT INTO activity_logs (task_id, action, details)
                                VALUES (:task_id, :action, CAST(:details AS jsonb))
                            """),
                            {
                                "task_id": reminder["task_id"],
                                "action": action,
                                "details": json.dumps(details),
                            },
                        )
                finally:
                    if is_pg:
                        lock_conn.execute(
                            text("SELECT pg_advisory_unlock(hashtext(:rid))"),
                            {"rid": reminder_id},
                        )

        return summary
    except Exception as error:
        logger.warning("Reminder worker cycle failed: %s", type(error).__name__)
        return summary


def _run_cycle():
    write_worker_heartbeat("running")
    process_pending_reminders()


def start_reminder_worker():
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        _run_cycle,
        trigger="interval",
        seconds=CHECK_INTERVAL_SECONDS,
        id="taskpulse_reminder_worker",
        max_instances=1,
        coalesce=True,
    )

    def _stop_handler(*_):
        write_worker_heartbeat("stopped")
        if scheduler.running:
            scheduler.shutdown(wait=False)

    signal.signal(signal.SIGINT, _stop_handler)
    signal.signal(signal.SIGTERM, _stop_handler)

    print("====================================")
    print("         TASKPULSE REMINDER WORKER")
    print("====================================")
    print(f"Checking pending reminders every {CHECK_INTERVAL_SECONDS} seconds.")
    print("Press CTRL+C to stop.")

    write_worker_heartbeat("running")
    try:
        _run_cycle()
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        write_worker_heartbeat("stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    start_reminder_worker()
