from datetime import datetime, timedelta, timezone
from uuid import uuid4

from services import task_workflow
from tests.conftest import FakeEngine


def test_create_task_syncs_calendar_and_reminder(monkeypatch):
    task_id = uuid4()
    due_at = datetime.now(timezone.utc) + timedelta(days=2)
    recorded_sql = []

    def handler(sql, params):
        recorded_sql.append((sql, params))
        if "FROM tasks" in sql and "LOWER(title)" in sql:
            return []
        if "INSERT INTO tasks" in sql:
            return [{
                "id": task_id,
                "title": params["title"],
                "description": params["description"],
                "due_at": params["due_at"],
                "priority": params["priority"],
                "status": "pending",
            }]
        if "SELECT google_event_id FROM calendar_events" in sql:
            return []
        return []

    fake_engine = FakeEngine(handler)
    monkeypatch.setattr(task_workflow, "engine", fake_engine)
    monkeypatch.setattr(task_workflow, "create_event", lambda **kwargs: {"success": True, "event_id": "gcal-1"})
    monkeypatch.setattr(task_workflow, "schedule_task_reminder", lambda tid: {"success": True, "scheduled": True})

    result = task_workflow.create_task("AI Capstone", "Submit slides", due_at, "high")
    assert result["success"] is True
    assert result["calendar_synced"] is True
    assert result["reminder_scheduled"] is True
    assert result["task"]["id"] == str(task_id)
    assert any("INSERT INTO calendar_events" in s for s, _ in recorded_sql)


def test_create_task_prevents_duplicate_active_task(monkeypatch):
    existing_id = uuid4()
    due_at = datetime.now(timezone.utc) + timedelta(days=2)

    def handler(sql, params):
        if "FROM tasks" in sql and "LOWER(title)" in sql:
            return [{
                "id": existing_id,
                "title": "AI Capstone",
                "description": "Submit slides",
                "due_at": due_at,
                "priority": "high",
                "status": "pending",
            }]
        raise AssertionError(f"Unexpected SQL when duplicate detected: {sql}")

    monkeypatch.setattr(task_workflow, "engine", FakeEngine(handler))
    result = task_workflow.create_task("AI Capstone", "Submit slides", due_at, "high")
    assert result["success"] is True
    assert result["duplicate_prevented"] is True
    assert result["task"]["id"] == str(existing_id)


def test_update_task_with_due_at_logs_json_safely_and_reschedules(monkeypatch):
    task_id = uuid4()
    new_due = datetime.now(timezone.utc) + timedelta(days=3)
    caller_updates = {"due_at": new_due, "priority": "high"}
    update_called = {}

    def handler(sql, params):
        if "UPDATE tasks" in sql:
            return [{
                "id": task_id,
                "title": "AI Capstone",
                "description": "Updated",
                "due_at": new_due,
                "priority": "high",
                "status": "pending",
            }]
        if "SELECT google_event_id FROM calendar_events" in sql:
            return [{"google_event_id": "gcal-123"}]
        return []

    def fake_update_event(**kwargs):
        update_called.update(kwargs)
        return {"success": True, "event_id": kwargs["event_id"]}

    monkeypatch.setattr(task_workflow, "engine", FakeEngine(handler))
    monkeypatch.setattr(task_workflow, "update_event", fake_update_event)
    monkeypatch.setattr(task_workflow, "schedule_task_reminder", lambda tid: {"success": True, "scheduled": True})

    result = task_workflow.update_task(task_id, caller_updates)
    assert result["success"] is True
    assert "task_id" not in caller_updates
    assert update_called["event_id"] == "gcal-123"
    assert update_called["end_time"] == new_due


def test_complete_task_cancels_pending_reminders(monkeypatch):
    task_id = uuid4()
    cancelled = []

    def handler(sql, params):
        if "UPDATE tasks SET status = 'completed'" in sql:
            return [{
                "id": task_id,
                "title": "Finish report",
                "description": "",
                "due_at": datetime.now(timezone.utc),
                "priority": "medium",
                "status": "completed",
            }]
        if "UPDATE reminders SET sent_status = 'cancelled'" in sql:
            cancelled.append(params["task_id"])
            return []
        return []

    monkeypatch.setattr(task_workflow, "engine", FakeEngine(handler))
    result = task_workflow.complete_task(task_id)
    assert result["success"] is True
    assert result["reminders_cancelled"] is True
    assert cancelled == [str(task_id)]


def test_delete_task_aborts_if_calendar_delete_fails(monkeypatch):
    task_id = uuid4()

    def handler(sql, params):
        if "SELECT id, title FROM tasks" in sql:
            return [{"id": task_id, "title": "Protected task"}]
        if "SELECT google_event_id FROM calendar_events" in sql:
            return [{"google_event_id": "gcal-err"}]
        raise AssertionError(f"Task should not be deleted when Calendar fails: {sql}")

    monkeypatch.setattr(task_workflow, "engine", FakeEngine(handler))
    monkeypatch.setattr(
        task_workflow,
        "delete_event",
        lambda eid: {"success": False, "error_code": 500, "message": "Remote failure"},
    )
    result = task_workflow.delete_task(task_id)
    assert result["success"] is False
    assert "not deleted" in result["message"].lower()


def test_delete_task_cleans_db_when_calendar_returns_404(monkeypatch):
    task_id = uuid4()
    executed = []

    def handler(sql, params):
        executed.append(sql)
        if "SELECT id, title FROM tasks" in sql:
            return [{"id": task_id, "title": "Old task"}]
        if "SELECT google_event_id FROM calendar_events" in sql:
            return [{"google_event_id": "missing-gcal"}]
        if "FROM reminders" in sql:
            return []
        return []

    monkeypatch.setattr(task_workflow, "engine", FakeEngine(handler))
    monkeypatch.setattr(
        task_workflow,
        "delete_event",
        lambda eid: {"success": False, "error_code": 404, "message": "Not found"},
    )
    result = task_workflow.delete_task(task_id)
    assert result["success"] is True
    assert any("DELETE FROM tasks" in sql for sql in executed)
