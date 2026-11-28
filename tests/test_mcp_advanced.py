import asyncio
import json
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import mcp.types as mcp_types
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app import agent_service
from mcp_server import task_server
from tests.conftest import FakeEngine


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_mcp_sampling_approval_and_denial_over_stdio(monkeypatch):
    # Verify real MCP server -> client Sampling flow over stdio with mocked Gemini backend
    class FakeAsyncModels:
        async def generate_content(self, model, contents, config):
            return SimpleNamespace(text="Prioritize high-priority overdue work first.")

    monkeypatch.setattr(agent_service, "get_gemini_client", lambda: SimpleNamespace(aio=SimpleNamespace(models=FakeAsyncModels())))

    async def run_sampling(approved: bool):
        sampling_events = []
        async with agent_service.open_mcp_session(
            transport="stdio",
            allow_sampling=approved,
            sampling_events=sampling_events,
        ) as session:
            result = await session.call_tool(
                "request_ai_sampling",
                arguments={"prompt": "Summarize top priorities", "include_task_context": False, "max_tokens": 256},
            )
            payload = json.loads(result.content[0].text)
            return payload, sampling_events

    ok_payload, ok_events = asyncio.run(run_sampling(True))
    assert ok_payload["success"] is True
    assert "Prioritize high-priority" in ok_payload["response"]
    assert ok_events[0]["approved"] is True

    denied_payload, denied_events = asyncio.run(run_sampling(False))
    assert denied_payload["success"] is False
    assert denied_payload["declined"] is True
    assert denied_events[0]["approved"] is False


def test_mcp_elicitation_task_calendar_and_confirmation_flows(monkeypatch):
    task_id = uuid4()
    created_calls = []

    def fake_create_task(title, description, due_at, priority):
        created_calls.append((title, priority))
        return {
            "success": True,
            "task": {
                "id": task_id,
                "title": title,
                "description": description,
                "due_at": due_at,
                "priority": priority,
                "status": "pending",
            },
        }

    def fake_create_event(summary, start_time, end_time, description=""):
        return {"success": True, "event_id": "gcal-elicit-1", "event_title": summary}

    deleted_calls = []

    def fake_delete_task(tid):
        deleted_calls.append(str(tid))
        return {"success": True, "deleted_task": {"id": str(tid), "title": "Target"}}

    monkeypatch.setattr(task_server, "workflow_create_task", fake_create_task)
    monkeypatch.setattr(task_server, "create_event", fake_create_event)
    monkeypatch.setattr(task_server, "workflow_delete_task", fake_delete_task)
    monkeypatch.setattr(
        task_server,
        "engine",
        FakeEngine(lambda sql, p: [{"title": "Target Task"}] if "SELECT title FROM tasks" in sql else []),
    )

    class FakeSession:
        def __init__(self, result_obj):
            self._result_obj = result_obj

        async def elicit(self, message, schema):
            return self._result_obj

        async def send_resource_updated(self, uri):
            return None

        async def send_resource_list_changed(self):
            return None

    class FakeCtx:
        def __init__(self, elicit_result):
            self.session = FakeSession(elicit_result)

        async def info(self, msg, **extra):
            return None

        async def warning(self, msg, **extra):
            return None

        async def elicit(self, message, schema):
            return self.session._result_obj

    # 1. Accepted incomplete task elicitation
    accepted_task = SimpleNamespace(
        action="accept",
        data=SimpleNamespace(title="Elicited Task", due_at="2026-12-05 18:00", priority="high", description="Notes"),
    )
    res_ok = asyncio.run(task_server.elicit_create_task(title="", due_at="", ctx=FakeCtx(accepted_task)))
    assert res_ok["success"] is True
    assert created_calls == [("Elicited Task", "high")]

    # 2. Cancelled calendar elicitation
    cancelled_cal = SimpleNamespace(action="cancel", data=None)
    res_cal_cancel = asyncio.run(task_server.elicit_create_calendar_event(title="Standup", ctx=FakeCtx(cancelled_cal)))
    assert res_cal_cancel["success"] is False
    assert res_cal_cancel["action"] == "cancel"

    # 3. Declined sensitive confirmation
    declined_del = SimpleNamespace(action="decline", data=None)
    res_del_decline = asyncio.run(task_server.elicit_sensitive_action("delete_task", str(task_id), ctx=FakeCtx(declined_del)))
    assert res_del_decline["success"] is False
    assert res_del_decline["confirmed"] is False
    assert deleted_calls == []

    # 4. Confirmed sensitive deletion
    accepted_del = SimpleNamespace(action="accept", data=SimpleNamespace(confirm=True, reason="Obsolete"))
    res_del_ok = asyncio.run(task_server.elicit_sensitive_action("delete_task", str(task_id), ctx=FakeCtx(accepted_del)))
    assert res_del_ok["success"] is True
    assert res_del_ok["confirmed"] is True
    assert deleted_calls == [str(task_id)]


def test_mcp_elicitation_real_stdio_protocol_roundtrip():
    # Real MCP stdio protocol roundtrip verifying Elicitation cancellation & schema validation
    async def run_elicit_roundtrip():
        elicit_events = []
        async with agent_service.open_mcp_session(
            transport="stdio",
            elicitation_responses=None,
            elicitation_action="cancel",
            elicitation_events=elicit_events,
        ) as session:
            result = await session.call_tool(
                "elicit_create_calendar_event",
                arguments={"title": "Incomplete Meeting"},
            )
            return json.loads(result.content[0].text), elicit_events

    payload, events = asyncio.run(run_elicit_roundtrip())
    assert payload["success"] is False
    assert payload["action"] == "cancel"
    assert len(events) == 1
    assert "missing google calendar event details" in events[0]["message"].lower()


def test_streamable_http_transport_real_communication():
    port = _free_port()
    project_root = Path(__file__).resolve().parent.parent
    proc = subprocess.Popen(
        [sys.executable, "-m", "mcp_server.task_server", "--transport", "streamable-http", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(project_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        # Wait until Streamable HTTP MCP endpoint accepts connections
        for _ in range(30):
            try:
                r = httpx.get(url, timeout=1.5)
                if r.status_code in (200, 400, 405, 406):
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("Streamable HTTP MCP server failed to bind")

        async def check_http_mcp():
            async with agent_service.open_mcp_session(
                transport="streamable-http",
                server_url=url,
                elicitation_action="decline",
            ) as session:
                tools = await session.list_tools()
                resources = await session.list_resources()
                prompts = await session.list_prompts()
                elicit_res = await session.call_tool("elicit_create_task", arguments={"title": "Only Title"})
                return (
                    {t.name for t in tools.tools},
                    {str(r.uri) for r in resources.resources},
                    {p.name for p in prompts.prompts},
                    json.loads(elicit_res.content[0].text),
                )

        tool_names, res_uris, prompt_names, elicit_payload = asyncio.run(check_http_mcp())
        assert "create_task" in tool_names
        assert "request_ai_sampling" in tool_names
        assert "elicit_create_task" in tool_names
        assert "taskpulse://tasks" in res_uris
        assert "daily_productivity_planning" in prompt_names
        assert elicit_payload["success"] is False
        assert elicit_payload["action"] == "decline"
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=5)
        except Exception:
            proc.kill()
