from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app import ui_helpers

DASHBOARD_PATH = Path(__file__).resolve().parent.parent / "app" / "dashboard.py"


class FakeHttpResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


def _mock_requests(method, url, **kwargs):
    now = datetime.now(timezone.utc)
    if url.endswith("/health"):
        return FakeHttpResponse(200, {"success": True, "database": "Connected", "status": "Healthy"})
    if "/tasks" in url and method == "GET":
        return FakeHttpResponse(
            200,
            {
                "success": True,
                "count": 2,
                "tasks": [
                    {
                        "id": "11111111-1111-1111-1111-111111111111",
                        "title": "Submit AI Capstone",
                        "description": "Final deck",
                        "priority": "high",
                        "status": "pending",
                        "due_at": (now + timedelta(days=1)).isoformat(),
                        "created_at": now.isoformat(),
                        "updated_at": now.isoformat(),
                    },
                    {
                        "id": "22222222-2222-2222-2222-222222222222",
                        "title": "Completed Setup",
                        "description": "Done",
                        "priority": "medium",
                        "status": "completed",
                        "due_at": (now - timedelta(days=1)).isoformat(),
                        "created_at": (now - timedelta(days=2)).isoformat(),
                        "updated_at": now.isoformat(),
                    },
                ],
            },
        )
    if url.endswith("/api/reminders"):
        return FakeHttpResponse(200, {"success": True, "count": 0, "reminders": []})
    if "/api/activity" in url:
        return FakeHttpResponse(200, {"success": True, "count": 0, "activity": []})
    if url.endswith("/api/calendar-events"):
        return FakeHttpResponse(200, {"success": True, "count": 0, "events": []})
    if url.endswith("/api/emails"):
        return FakeHttpResponse(200, {"success": True, "count": 0, "emails": []})
    if url.endswith("/api/mcp/capabilities"):
        return FakeHttpResponse(
            200,
            {
                "success": True,
                "tools": [{"name": "create_task"}],
                "resources": [{"uri": "taskpulse://tasks", "description": "All tasks"}],
                "resource_templates": [{"uri_template": "taskpulse://tasks/{task_id}", "description": "Task"}],
                "prompts": [{"name": "daily_productivity_planning", "title": "Daily Planning", "description": "Plan", "arguments": [{"name": "focus_date", "required": True}]}],
            },
        )
    if url.endswith("/api/status"):
        return FakeHttpResponse(
            200,
            {
                "application": "TASKPULSE",
                "checked_at": now.isoformat(),
                "services": {
                    "fastapi": {"status": "Connected", "message": "OK"},
                    "database": {"status": "Connected", "message": "OK"},
                    "gemini": {"status": "Connected", "message": "OK"},
                    "mcp": {"status": "Connected", "message": "9 tools, 4 resources, 2 templates, 5 prompts"},
                    "calendar": {"status": "Connected", "message": "OK"},
                    "gmail": {"status": "Connected", "message": "OK"},
                    "reminder_worker": {"status": "Stopped", "message": "Stopped"},
                },
            },
        )
    if url.endswith("/api/info"):
        return FakeHttpResponse(200, {"application": "TASKPULSE", "auth_enabled": False, "reminder_lead_hours": 24})
    return FakeHttpResponse(200, {"success": True})


def test_dashboard_six_pages_render_dark_theme_and_removed_pages_absent():
    assert set(ui_helpers.PAGE_PATHS.keys()) == {
        "Dashboard",
        "AI Assistant",
        "Tasks",
        "Calendar",
        "Email Activity",
        "System Status",
    }
    assert not (Path(__file__).resolve().parent.parent / "app" / "app_pages" / "settings.py").exists()
    assert not (Path(__file__).resolve().parent.parent / "app" / "app_pages" / "reminders.py").exists()

    ui_helpers.refresh_data()
    with patch("requests.request", side_effect=_mock_requests):
        at = AppTest.from_file(DASHBOARD_PATH, default_timeout=15).run()
        assert not at.exception
        metric_values = [m.value for m in at.metric]
        assert "2" in metric_values
        assert "1" in metric_values
        badges = [str(b.proto) for b in at.get("badge")]
        assert not any("Backend Online" in b or "Backend Offline" in b for b in badges)
        assert not any("Active Workspace" in m.value for m in at.sidebar.markdown)
        assert any(b.label == "Get Started with AI" for b in at.sidebar.button)
        assert any("NAGA POOJITH" in h.value for h in at.header)

        for page_path in (
            "app_pages/assistant.py",
            "app_pages/tasks.py",
            "app_pages/calendar_page.py",
            "app_pages/email_activity.py",
            "app_pages/system_status.py",
        ):
            at.switch_page(page_path).run()
            assert not at.exception, f"Page {page_path} raised: {at.exception}"


def test_dashboard_shows_lock_gate_when_api_returns_401():
    ui_helpers.refresh_data()
    with patch("requests.request", return_value=FakeHttpResponse(401, {"detail": "Unauthorized"})):
        at = AppTest.from_file(DASHBOARD_PATH, default_timeout=15).run()
        assert not at.exception
        titles = [t.value for t in at.title]
        assert any("Workspace Access" in t for t in titles)
