import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_server import task_server
from tests.conftest import FakeEngine

EXPECTED_TOOLS = {
    "create_task",
    "list_tasks",
    "update_task",
    "complete_task",
    "delete_task",
    "create_calendar_event",
    "list_calendar_events",
    "update_calendar_event",
    "delete_calendar_event",
}

EXPECTED_RESOURCES = {
    "taskpulse://tasks",
    "taskpulse://tasks/upcoming",
    "taskpulse://calendar/events",
    "taskpulse://productivity/summary",
}

EXPECTED_TEMPLATES = {
    "taskpulse://tasks/{task_id}",
    "taskpulse://calendar/events/{event_id}",
}

EXPECTED_PROMPTS = {
    "daily_productivity_planning",
    "weekly_task_review",
    "task_prioritization",
    "overdue_task_analysis",
    "meeting_preparation",
}


def test_mcp_stdio_server_exposes_tools_resources_templates_and_prompts():
    project_root = Path(__file__).resolve().parent.parent

    async def discover():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_server.task_server"],
            cwd=str(project_root),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_res = await session.list_tools()
                resources_res = await session.list_resources()
                templates_res = await session.list_resource_templates()
                prompts_res = await session.list_prompts()
                rendered = await session.get_prompt("daily_productivity_planning", {"focus_date": "2026-11-27"})
                return (
                    {t.name for t in tools_res.tools},
                    [list((t.inputSchema or {}).get("properties", {}).keys()) for t in tools_res.tools],
                    {str(r.uri) for r in resources_res.resources},
                    {t.uriTemplate for t in templates_res.resourceTemplates},
                    {p.name: [(a.name, bool(a.required)) for a in (p.arguments or [])] for p in prompts_res.prompts},
                    [m.role for m in rendered.messages],
                )

    tool_names, tool_props, res_uris, tpl_uris, prompts_info, rendered_roles = asyncio.run(discover())
    assert EXPECTED_TOOLS.issubset(tool_names)
    assert {"request_ai_sampling", "elicit_create_task", "elicit_create_calendar_event", "elicit_sensitive_action"}.issubset(tool_names)
    assert all("ctx" not in props for props in tool_props)
    assert res_uris == EXPECTED_RESOURCES
    assert tpl_uris == EXPECTED_TEMPLATES
    assert set(prompts_info.keys()) == EXPECTED_PROMPTS
    assert all(any(req for _, req in args) for args in prompts_info.values())
    assert rendered_roles == ["user", "assistant"]


def test_mcp_create_task_validation_and_workflow_with_notifications(monkeypatch):
    bad = asyncio.run(task_server.create_task(title="  ", due_at="2026-12-01 18:00"))
    assert bad["success"] is False

    bad_prio = asyncio.run(task_server.create_task(title="Valid", due_at="2026-12-01 18:00", priority="urgent"))
    assert bad_prio["success"] is False

    captured = {}

    def fake_create(title, description, due_at, priority):
        captured.update({"title": title, "description": description, "due_at": due_at, "priority": priority})
        return {
            "success": True,
            "task": {
                "id": uuid4(),
                "title": title,
                "description": description,
                "due_at": due_at,
                "priority": priority,
                "status": "pending",
            },
        }

    progress_calls = []
    info_calls = []
    updated_uris = []

    class FakeSession:
        async def send_resource_updated(self, uri):
            updated_uris.append(str(uri))

        async def send_resource_list_changed(self):
            updated_uris.append("LIST_CHANGED")

    class FakeCtx:
        session = FakeSession()

        async def report_progress(self, progress, total=None, message=None):
            progress_calls.append((progress, total, message))

        async def info(self, message, **extra):
            info_calls.append(message)

        async def warning(self, message, **extra):
            info_calls.append(message)

    monkeypatch.setattr(task_server, "workflow_create_task", fake_create)
    res = asyncio.run(
        task_server.create_task(title="Prepare demo", due_at="2026-12-01 18:00", priority="high", ctx=FakeCtx())
    )
    assert res["success"] is True
    assert captured["description"] == ""
    assert res["task"]["priority"] == "high"
    assert len(progress_calls) == 3
    assert len(info_calls) == 1
    assert "taskpulse://tasks" in updated_uris
    assert "LIST_CHANGED" in updated_uris


def test_mcp_list_and_invalid_uuid_tools(monkeypatch):
    assert task_server.list_tasks("invalid_status")["success"] is False
    assert asyncio.run(task_server.complete_task("not-a-uuid"))["success"] is False
    assert asyncio.run(task_server.delete_task("not-a-uuid"))["success"] is False
    assert asyncio.run(task_server.update_task("not-a-uuid", title="X"))["success"] is False

    sample_id = uuid4()

    def handler(sql, params):
        if "FROM tasks" in sql:
            return [{
                "id": sample_id,
                "title": "Sample",
                "description": "Desc",
                "due_at": task_server.convert_to_ist("2026-12-01 18:00"),
                "priority": "medium",
                "status": "pending",
            }]
        return []

    monkeypatch.setattr(task_server, "engine", FakeEngine(handler))
    listed = task_server.list_tasks("pending")
    assert listed["success"] is True
    assert listed["total_tasks"] == 1
    assert listed["tasks"][0]["id"] == str(sample_id)


def test_mcp_resources_and_templates_return_real_data(monkeypatch):
    tid = uuid4()
    future_due = datetime.now(timezone.utc) + timedelta(days=1)

    def handler(sql, params):
        if "SELECT status, priority, due_at FROM tasks" in sql:
            return [{"status": "pending", "priority": "high", "due_at": future_due}]
        if "GROUP BY sent_status" in sql:
            return [{"sent_status": "pending", "cnt": 1}]
        if "WHERE id = :task_id" in sql:
            return [{
                "id": tid,
                "title": "MCP Spec Task",
                "description": "Verify template",
                "due_at": future_due,
                "priority": "high",
                "status": "pending",
                "created_at": future_due,
                "updated_at": future_due,
            }]
        if "FROM calendar_events WHERE task_id" in sql:
            return [{"google_event_id": "gcal-1", "event_status": "created"}]
        if "FROM reminders" in sql:
            return []
        if "FROM tasks" in sql:
            return [{
                "id": tid,
                "title": "MCP Spec Task",
                "description": "Verify template",
                "due_at": future_due,
                "priority": "high",
                "status": "pending",
                "created_at": future_due,
                "updated_at": future_due,
            }]
        if "FROM calendar_events ce" in sql:
            return [{"task_id": tid, "google_event_id": "gcal-1", "event_status": "created", "task_title": "MCP Spec Task", "task_status": "pending"}]
        return []

    monkeypatch.setattr(task_server, "engine", FakeEngine(handler))
    monkeypatch.setattr(task_server, "list_events", lambda max_results=50: {"success": True, "events": [{"event_id": "gcal-1", "title": "MCP Spec Task", "start": future_due.isoformat()}]})
    monkeypatch.setattr(task_server, "get_event", lambda eid: {"success": True, "event": {"event_id": eid, "title": "MCP Spec Task"}})

    all_tasks = json.loads(task_server.resource_all_tasks())
    assert all_tasks["total_tasks"] == 1

    upcoming = json.loads(task_server.resource_upcoming_tasks())
    assert upcoming["upcoming_count"] == 1

    summary = json.loads(task_server.resource_productivity_summary())
    assert summary["total_tasks"] == 1
    assert summary["reminders"]["pending"] == 1

    by_id = json.loads(task_server.resource_task_by_id(str(tid)))
    assert by_id["success"] is True
    assert by_id["calendar_link"]["google_event_id"] == "gcal-1"

    cal_all = json.loads(task_server.resource_calendar_events())
    assert cal_all["count"] == 1
    assert cal_all["events"][0]["task_title"] == "MCP Spec Task"

    cal_one = json.loads(task_server.resource_calendar_event_by_id("gcal-1"))
    assert cal_one["success"] is True
    assert cal_one["linked_task"]["task_title"] == "MCP Spec Task"
