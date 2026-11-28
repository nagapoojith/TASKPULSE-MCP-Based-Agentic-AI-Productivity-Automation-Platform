from datetime import datetime, timedelta, timezone
from uuid import uuid4

from services import reminder_service
from tests.conftest import FakeEngine


def test_schedule_task_reminder_for_future_task(monkeypatch):
    task_id = str(uuid4())
    due_at = datetime.now(timezone.utc) + timedelta(days=2)
    monkeypatch.setenv("TASKPULSE_REMINDER_HOURS", "24")

    def handler(sql, params):
        if "FROM tasks" in sql:
            return [{"id": task_id, "title": "Exam", "due_at": due_at, "status": "pending"}]
        if "SELECT reminder_time FROM reminders" in sql:
            return []
        if "INSERT INTO reminders" in sql:
            return [{"id": uuid4(), "sent_status": "pending"}]
        return []

    monkeypatch.setattr(reminder_service, "engine", FakeEngine(handler))
    res = reminder_service.schedule_task_reminder(task_id)
    assert res["success"] is True
    assert res["scheduled"] is True


def test_schedule_skips_completed_and_past_tasks(monkeypatch):
    task_id = str(uuid4())
    past_due = datetime.now(timezone.utc) - timedelta(hours=2)

    def completed_handler(sql, params):
        return [{"id": task_id, "title": "Done", "due_at": past_due, "status": "completed"}]

    monkeypatch.setattr(reminder_service, "engine", FakeEngine(completed_handler))
    res_completed = reminder_service.schedule_task_reminder(task_id)
    assert res_completed["success"] is False

    def past_handler(sql, params):
        return [{"id": task_id, "title": "Late", "due_at": past_due, "status": "pending"}]

    monkeypatch.setattr(reminder_service, "engine", FakeEngine(past_handler))
    res_past = reminder_service.schedule_task_reminder(task_id)
    assert res_past["success"] is True
    assert res_past["scheduled"] is False


def test_process_pending_reminders_never_sets_invalid_processing_status(monkeypatch):
    rem_id = uuid4()
    task_id = uuid4()
    due_at = datetime.now(timezone.utc) + timedelta(hours=2)
    executed_sql = []

    def handler(sql, params):
        executed_sql.append(sql)
        if "pg_try_advisory_lock" in sql:
            return [{"pg_try_advisory_lock": True}]
        if "SELECT r.sent_status" in sql:
            return [{"sent_status": "pending"}]
        if "FROM reminders r" in sql and "JOIN tasks t" in sql:
            return [{
                "reminder_id": rem_id,
                "task_id": task_id,
                "reminder_time": datetime.now(timezone.utc) - timedelta(minutes=1),
                "title": "Submit Assignment",
                "description": "PDF upload",
                "due_at": due_at,
                "priority": "high",
            }]
        return []

    monkeypatch.setenv("TASKPULSE_NOTIFICATION_EMAIL", "notify@example.com")
    monkeypatch.setattr(reminder_service, "engine", FakeEngine(handler))
    monkeypatch.setattr(reminder_service, "send_email", lambda **kwargs: {"success": True, "message_id": "m1"})

    summary = reminder_service.process_pending_reminders()
    assert summary["processed"] == 1
    assert summary["sent"] == 1
    assert not any("processing" in sql.lower() for sql in executed_sql)
    assert any("SET sent_status = 'sent'" in sql for sql in executed_sql)


def test_process_pending_reminders_records_failed_delivery(monkeypatch):
    rem_id = uuid4()
    task_id = uuid4()
    executed = []

    def handler(sql, params):
        executed.append((sql, params))
        if "pg_try_advisory_lock" in sql:
            return [{"pg_try_advisory_lock": True}]
        if "SELECT r.sent_status" in sql:
            return [{"sent_status": "pending"}]
        if "FROM reminders r" in sql and "JOIN tasks t" in sql:
            return [{
                "reminder_id": rem_id,
                "task_id": task_id,
                "reminder_time": datetime.now(timezone.utc) - timedelta(minutes=1),
                "title": "Demo",
                "description": None,
                "due_at": datetime.now(timezone.utc) + timedelta(hours=1),
                "priority": "medium",
            }]
        return []

    monkeypatch.setenv("TASKPULSE_NOTIFICATION_EMAIL", "notify@example.com")
    monkeypatch.setattr(reminder_service, "engine", FakeEngine(handler))
    monkeypatch.setattr(reminder_service, "send_email", lambda **kwargs: {"success": False, "message": "Quota error"})

    summary = reminder_service.process_pending_reminders()
    assert summary["failed"] == 1
    assert any("SET sent_status = 'failed'" in sql for sql, _ in executed)
    assert any(params.get("action") == "email_failed" for _, params in executed)


def test_worker_heartbeat_reporting(monkeypatch, tmp_path):
    hb_file = tmp_path / "heartbeat.json"
    monkeypatch.setenv("TASKPULSE_HEARTBEAT_FILE", str(hb_file))

    assert reminder_service.check_reminder_worker_status()["status"] == "Stopped"

    reminder_service.write_worker_heartbeat("running")
    running = reminder_service.check_reminder_worker_status()
    assert running["status"] == "Connected"

    reminder_service.write_worker_heartbeat("stopped")
    stopped = reminder_service.check_reminder_worker_status()
    assert stopped["status"] == "Stopped"


def test_process_pending_reminders_sends_branded_html_and_plain_text(monkeypatch):
    rem_id = uuid4()
    task_id = uuid4()
    due_at = datetime.now(timezone.utc) + timedelta(hours=3)
    captured = {}

    def handler(sql, params):
        if "pg_try_advisory_lock" in sql:
            return [{"pg_try_advisory_lock": True}]
        if "SELECT r.sent_status" in sql:
            return [{"sent_status": "pending"}]
        if "FROM reminders r" in sql and "JOIN tasks t" in sql:
            return [{
                "reminder_id": rem_id,
                "task_id": task_id,
                "reminder_time": datetime.now(timezone.utc) - timedelta(minutes=1),
                "title": "Submit Architecture Slides",
                "description": "Upload final deck to portal",
                "due_at": due_at,
                "priority": "high",
                "status": "in_progress",
            }]
        return []

    def fake_send(**kwargs):
        captured.update(kwargs)
        return {"success": True, "message_id": "msg-html-rem"}

    monkeypatch.setenv("TASKPULSE_NOTIFICATION_EMAIL", "notify@example.com")
    monkeypatch.setattr(reminder_service, "engine", FakeEngine(handler))
    monkeypatch.setattr(reminder_service, "send_email", fake_send)

    summary = reminder_service.process_pending_reminders()
    assert summary["sent"] == 1
    assert "Submit Architecture Slides" in captured["subject"]
    assert "TASKPULSE" in captured["body"]
    assert "#6C5CE7" in captured["html_body"]
    assert "#252B50" in captured["html_body"]
    assert "In Progress" in captured["html_body"]
    assert "High Priority" in captured["html_body"]
    assert "Open TASKPULSE" in captured["html_body"]
    assert "taskpulse-logo" in captured["inline_images"]
