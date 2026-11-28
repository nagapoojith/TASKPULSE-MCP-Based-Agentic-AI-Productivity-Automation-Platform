import asyncio
from types import SimpleNamespace

from app import agent_service


def test_get_system_prompt_contains_ist_resources_and_delete_confirmation():
    prompt = agent_service.get_system_prompt()
    assert "Asia/Kolkata" in prompt
    assert "taskpulse://tasks" in prompt
    assert "confirmation" in prompt.lower()
    assert "YYYY-MM-DD HH:MM" in prompt


def test_convert_mcp_tools_builds_gemini_declarations_including_resource_reader():
    fake_tools = [
        SimpleNamespace(
            name="list_tasks",
            description="List tasks",
            inputSchema={"type": "object", "properties": {"status": {"type": "string"}}},
        )
    ]
    gemini_tool = agent_service.convert_mcp_tools(fake_tools, include_resource_reader=True)
    names = [d.name for d in gemini_tool.function_declarations]
    assert names == ["list_tasks", "read_mcp_resource"]


def test_process_message_executes_tool_reads_resource_and_handles_prompt(monkeypatch):
    call_count = {"gen": 0}

    class FakeAsyncModels:
        async def generate_content(self, model, contents, config):
            call_count["gen"] += 1
            if call_count["gen"] == 1:
                fn_call = SimpleNamespace(name="list_tasks", args={"status": "pending"})
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content={"role": "model", "parts": []})],
                    function_calls=[fn_call],
                    text="",
                )
            if call_count["gen"] == 2:
                res_call = SimpleNamespace(name="read_mcp_resource", args={"uri": "taskpulse://tasks/upcoming"})
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content={"role": "model", "parts": []})],
                    function_calls=[res_call],
                    text="",
                )
            return SimpleNamespace(
                candidates=[SimpleNamespace(content={"role": "model", "parts": []})],
                function_calls=[],
                text="You have 1 pending task: Finish AI project.",
            )

    fake_client = SimpleNamespace(aio=SimpleNamespace(models=FakeAsyncModels()))
    monkeypatch.setattr(agent_service, "get_gemini_client", lambda: fake_client)

    class FakeSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def initialize(self):
            return None

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="list_tasks",
                        description="List tasks",
                        inputSchema={"type": "object", "properties": {}},
                    )
                ]
            )

        async def list_resources(self):
            return SimpleNamespace(resources=[SimpleNamespace(uri="taskpulse://tasks", name="tasks_list", description="All tasks")])

        async def list_resource_templates(self):
            return SimpleNamespace(resourceTemplates=[SimpleNamespace(uriTemplate="taskpulse://tasks/{task_id}", name="task_by_id", description="Task")])

        async def list_prompts(self):
            return SimpleNamespace(prompts=[SimpleNamespace(name="daily_productivity_planning", description="Plan day")])

        async def read_resource(self, uri):
            return SimpleNamespace(contents=[SimpleNamespace(text='{"upcoming_count": 1}')])

        async def get_prompt(self, name, arguments):
            return SimpleNamespace(messages=[SimpleNamespace(role="user", content=SimpleNamespace(text=f"Plan for {arguments.get('focus_date')}"))])

        async def call_tool(self, name, arguments, progress_callback=None):
            if progress_callback:
                await progress_callback(1, 1, "Listed tasks")
            return SimpleNamespace(
                isError=False,
                content=[SimpleNamespace(text='{"success": true, "total_tasks": 1}')],
            )

    class FakeStdio:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return (None, None)

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(agent_service, "stdio_client", FakeStdio)
    monkeypatch.setattr(agent_service, "ClientSession", FakeSession)

    result = asyncio.run(
        agent_service.process_message(
            "Plan my day",
            [],
            prompt_name="daily_productivity_planning",
            prompt_args={"focus_date": "today"},
        )
    )
    assert result["success"] is True
    assert "Finish AI project" in result["reply"]
    assert {"name": "list_tasks", "success": True} in result["tools_used"]
    assert {"name": "resource:taskpulse://tasks/upcoming", "success": True} in result["tools_used"]
    assert "taskpulse://tasks/upcoming" in result["resources_read"]
    assert len(result["progress_events"]) == 1
