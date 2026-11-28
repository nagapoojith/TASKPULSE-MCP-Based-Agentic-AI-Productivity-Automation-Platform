from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from app import main
from tests.conftest import FakeEngine

client = TestClient(main.app)


def test_root_and_health_endpoints(monkeypatch):
    res_root = client.get("/")
    assert res_root.status_code == 200
    assert res_root.json()["success"] is True

    monkeypatch.setattr(main, "engine", FakeEngine(lambda sql, p: [{"ok": 1}]))
    res_health = client.get("/health")
    assert res_health.status_code == 200
    assert res_health.json()["database"] == "Connected"

    def broken_handler(sql, p):
        raise RuntimeError("secret-db-connection-string")

    monkeypatch.setattr(main, "engine", FakeEngine(broken_handler))
    res_fail = client.get("/health")
    assert res_fail.status_code == 503
    assert "secret-db-connection-string" not in res_fail.text


def test_api_auth_enforcement_and_production_fail_closed(monkeypatch):
    monkeypatch.setattr(main, "engine", FakeEngine(lambda sql, p: []))

    monkeypatch.setenv("TASKPULSE_API_TOKEN", "super-secret-token")
    monkeypatch.setenv("TASKPULSE_ENV", "development")

    assert client.get("/tasks").status_code == 401
    assert client.get("/tasks", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/tasks", headers={"Authorization": "Bearer super-secret-token"}).status_code == 200
    # /health stays accessible for readiness probes
    assert client.get("/health").status_code == 200

    # Production fail-closed check when token is missing
    monkeypatch.delenv("TASKPULSE_API_TOKEN", raising=False)
    monkeypatch.setenv("TASKPULSE_ENV", "production")
    assert client.get("/tasks").status_code == 503


def test_task_endpoints_and_validation(monkeypatch):
    monkeypatch.delenv("TASKPULSE_API_TOKEN", raising=False)
    monkeypatch.setenv("TASKPULSE_ENV", "development")
    task_id = uuid4()

    bad = client.post(
        "/tasks",
        json={"title": " ", "description": "x", "priority": "medium", "due_at": "2026-12-01T18:00:00+05:30"},
    )
    assert bad.status_code == 400

    monkeypatch.setattr(
        main,
        "workflow_create_task",
        lambda title, desc, due, prio: {
            "success": True,
            "task": {"id": str(task_id), "title": title, "priority": prio, "status": "pending"},
            "calendar_synced": True,
            "reminder_scheduled": True,
        },
    )
    created = client.post(
        "/tasks",
        json={"title": "Build API", "description": "FastAPI", "priority": "high", "due_at": "2026-12-01T18:00:00+05:30"},
    )
    assert created.status_code == 201
    assert created.json()["task"]["id"] == str(task_id)

    monkeypatch.setattr(
        main,
        "engine",
        FakeEngine(lambda sql, p: [{
            "id": task_id,
            "title": "Build API",
            "description": "FastAPI",
            "priority": "high",
            "status": "pending",
            "due_at": datetime(2026, 12, 1, 12, 30, tzinfo=timezone.utc),
        }]),
    )
    listed = client.get("/tasks")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    fetched = client.get(f"/tasks/{task_id}")
    assert fetched.status_code == 200

    monkeypatch.setattr(main, "workflow_complete_task", lambda tid: {"success": True, "reminders_cancelled": True})
    completed = client.patch(f"/tasks/{task_id}/complete")
    assert completed.status_code == 200

    monkeypatch.setattr(main, "workflow_delete_task", lambda tid: {"success": True, "deleted_task": {"id": str(tid)}})
    deleted = client.delete(f"/tasks/{task_id}")
    assert deleted.status_code == 200


def test_chat_status_and_api_info_no_secrets(monkeypatch):
    monkeypatch.delenv("TASKPULSE_API_TOKEN", raising=False)
    monkeypatch.setenv("TASKPULSE_ENV", "development")

    async def fake_process_message(msg, history):
        return {"success": True, "reply": f"Processed: {msg}", "tools_used": [{"name": "list_tasks", "success": True}]}

    monkeypatch.setattr(main, "process_message", fake_process_message)
    chat_res = client.post("/chat", json={"message": "Show pending tasks", "history": []})
    assert chat_res.status_code == 200
    assert "Processed: Show pending tasks" in chat_res.json()["response"]

    assert client.post("/chat", json={"message": "   ", "history": []}).status_code == 400

    info_res = client.get("/api/info")
    assert info_res.status_code == 200
    body = info_res.text.lower()
    assert "api_key" not in body
    assert "database_url" not in body
    assert "refresh_token" not in body


def test_mcp_discovery_and_resource_prompt_endpoints(monkeypatch):
    monkeypatch.delenv("TASKPULSE_API_TOKEN", raising=False)
    monkeypatch.setenv("TASKPULSE_ENV", "development")

    async def fake_caps():
        return {"tools": [{"name": "create_task"}], "resources": [{"uri": "taskpulse://tasks"}], "resource_templates": [], "prompts": []}

    async def fake_read(uri):
        return {"success": True, "uri": uri, "data": {"total_tasks": 2}}

    async def fake_prompt(name, args):
        return {"success": True, "prompt": name, "messages": [{"role": "user", "content": "Hello"}]}

    monkeypatch.setattr(main, "fetch_mcp_capabilities", fake_caps)
    monkeypatch.setattr(main, "read_mcp_resource_uri", fake_read)
    monkeypatch.setattr(main, "render_mcp_prompt", fake_prompt)

    caps_res = client.get("/api/mcp/capabilities")
    assert caps_res.status_code == 200
    assert caps_res.json()["tools"][0]["name"] == "create_task"

    bad_uri = client.get("/api/mcp/resources", params={"uri": "http://invalid"})
    assert bad_uri.status_code == 400

    res_ok = client.get("/api/mcp/resources", params={"uri": "taskpulse://tasks"})
    assert res_ok.status_code == 200
    assert res_ok.json()["data"]["total_tasks"] == 2

    prompt_ok = client.post("/api/mcp/prompts/render", json={"prompt_name": "daily_productivity_planning", "arguments": {"focus_date": "today"}})
    assert prompt_ok.status_code == 200
    assert prompt_ok.json()["success"] is True
