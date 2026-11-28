import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import httpx
import mcp.types as mcp_types
from google.genai import types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import AnyUrl

from services.gemini_client import MODEL, get_gemini_client

logger = logging.getLogger("taskpulse.agent")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
IST = ZoneInfo("Asia/Kolkata")


def get_default_mcp_transport() -> str:
    val = os.getenv("MCP_TRANSPORT", "stdio").strip().lower()
    return val if val in ("stdio", "streamable-http") else "stdio"


def get_default_mcp_server_url() -> str:
    return os.getenv("MCP_SERVER_URL", "http://127.0.0.1:8001/mcp").strip()


def _mcp_server_params() -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.task_server"],
        cwd=str(PROJECT_ROOT),
    )


def create_sampling_callback(
    *,
    allow_sampling: bool = False,
    approval_callback: Callable[[mcp_types.CreateMessageRequestParams], bool] | None = None,
    sampling_events: list[dict] | None = None,
):
    """Build an official MCP sampling_callback backed by Gemini with user approval."""

    async def sampling_callback(context, params: mcp_types.CreateMessageRequestParams):
        prompt_preview = ""
        contents: list[types.Content] = []
        for msg in params.messages:
            text_val = getattr(msg.content, "text", str(msg.content))
            if not prompt_preview and msg.role == "user":
                prompt_preview = text_val[:200]
            contents.append(
                types.Content(
                    role="model" if msg.role == "assistant" else "user",
                    parts=[types.Part.from_text(text=text_val)],
                )
            )

        approved = approval_callback(params) if approval_callback is not None else allow_sampling
        if not approved:
            if sampling_events is not None:
                sampling_events.append(
                    {
                        "approved": False,
                        "prompt_preview": prompt_preview,
                        "reason": "User approval not granted for MCP sampling.",
                    }
                )
            return mcp_types.ErrorData(
                code=mcp_types.INVALID_REQUEST,
                message="MCP sampling request was declined by user approval policy.",
            )

        client = get_gemini_client()
        config_kwargs: dict = {
            "max_output_tokens": params.maxTokens,
            "temperature": params.temperature if params.temperature is not None else 0.2,
        }
        if params.systemPrompt:
            config_kwargs["system_instruction"] = params.systemPrompt
        if params.stopSequences:
            config_kwargs["stop_sequences"] = list(params.stopSequences)

        response = await client.aio.models.generate_content(
            model=MODEL,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )
        reply_text = (response.text or "").strip() if response else ""
        if not reply_text:
            reply_text = "No AI response was generated."

        if sampling_events is not None:
            sampling_events.append(
                {
                    "approved": True,
                    "model": MODEL,
                    "prompt_preview": prompt_preview,
                    "reply_preview": reply_text[:200],
                }
            )

        return mcp_types.CreateMessageResult(
            role="assistant",
            content=mcp_types.TextContent(type="text", text=reply_text),
            model=MODEL,
            stopReason="endTurn",
        )

    return sampling_callback


def create_elicitation_callback(
    *,
    elicitation_responses: dict | None = None,
    elicitation_action: str = "accept",
    elicitation_events: list[dict] | None = None,
    interactive_callback: Callable | None = None,
):
    """Build an official MCP elicitation_callback handling accept, decline, and cancel."""

    async def elicitation_callback(context, params):
        if interactive_callback is not None:
            result = interactive_callback(params)
            if elicitation_events is not None:
                elicitation_events.append(
                    {
                        "message": getattr(params, "message", ""),
                        "action": result.action,
                        "fields": list((result.content or {}).keys()) if result.content else [],
                    }
                )
            return result

        action = elicitation_action if elicitation_action in ("accept", "decline", "cancel") else "cancel"
        if action != "accept":
            if elicitation_events is not None:
                elicitation_events.append(
                    {
                        "message": getattr(params, "message", ""),
                        "action": action,
                    }
                )
            return mcp_types.ElicitResult(action=action)

        schema = getattr(params, "requestedSchema", None) or {}
        props = schema.get("properties", {}) if isinstance(schema, dict) else {}
        required = set(schema.get("required", []) if isinstance(schema, dict) else [])

        if elicitation_responses is None:
            if elicitation_events is not None:
                elicitation_events.append(
                    {
                        "message": getattr(params, "message", ""),
                        "action": "cancel",
                        "schema": schema,
                        "reason": "Missing elicitation input from user.",
                    }
                )
            return mcp_types.ElicitResult(action="cancel")

        content: dict = {}
        for field_name, field_spec in props.items():
            if field_name in elicitation_responses:
                content[field_name] = elicitation_responses[field_name]
            elif "default" in field_spec:
                content[field_name] = field_spec["default"]
            elif field_name in required:
                if elicitation_events is not None:
                    elicitation_events.append(
                        {
                            "message": getattr(params, "message", ""),
                            "action": "cancel",
                            "schema": schema,
                            "missing_field": field_name,
                        }
                    )
                return mcp_types.ElicitResult(action="cancel")

        if elicitation_events is not None:
            elicitation_events.append(
                {
                    "message": getattr(params, "message", ""),
                    "action": "accept",
                    "fields": list(content.keys()),
                }
            )
        return mcp_types.ElicitResult(action="accept", content=content)

    return elicitation_callback


@asynccontextmanager
async def open_mcp_session(
    *,
    transport: str | None = None,
    server_url: str | None = None,
    allow_sampling: bool = False,
    sampling_approval_fn: Callable[[mcp_types.CreateMessageRequestParams], bool] | None = None,
    sampling_events: list[dict] | None = None,
    elicitation_responses: dict | None = None,
    elicitation_action: str = "accept",
    elicitation_events: list[dict] | None = None,
    interactive_elicitation_fn: Callable | None = None,
    logging_callback=None,
    message_handler=None,
):
    """Open an initialized MCP ClientSession over stdio or Streamable HTTP."""
    chosen_transport = (transport or get_default_mcp_transport()).strip().lower()
    sampling_cb = create_sampling_callback(
        allow_sampling=allow_sampling,
        approval_callback=sampling_approval_fn,
        sampling_events=sampling_events,
    )
    elicitation_cb = create_elicitation_callback(
        elicitation_responses=elicitation_responses,
        elicitation_action=elicitation_action,
        elicitation_events=elicitation_events,
        interactive_callback=interactive_elicitation_fn,
    )

    session_kwargs = {
        "sampling_capabilities": mcp_types.SamplingCapability(),
        "sampling_callback": sampling_cb,
        "elicitation_callback": elicitation_cb,
    }
    if logging_callback is not None:
        session_kwargs["logging_callback"] = logging_callback
    if message_handler is not None:
        session_kwargs["message_handler"] = message_handler

    if chosen_transport == "streamable-http":
        target_url = (server_url or get_default_mcp_server_url()).strip()
        headers = {}
        token = os.getenv("TASKPULSE_API_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(headers=headers, timeout=30.0) as http_client:
            async with streamable_http_client(target_url, http_client=http_client) as (read, write, _):
                async with ClientSession(read, write, **session_kwargs) as session:
                    await session.initialize()
                    yield session
    else:
        async with stdio_client(_mcp_server_params()) as (read, write):
            async with ClientSession(read, write, **session_kwargs) as session:
                await session.initialize()
                yield session


def convert_mcp_tools(
    mcp_tools,
    *,
    include_resource_reader: bool = True,
) -> types.Tool:
    declarations = [
        types.FunctionDeclaration(
            name=tool.name,
            description=tool.description or "",
            parameters_json_schema=tool.inputSchema,
        )
        for tool in mcp_tools
    ]
    if include_resource_reader:
        declarations.append(
            types.FunctionDeclaration(
                name="read_mcp_resource",
                description=(
                    "Read a live MCP resource or resource template URI from TASKPULSE "
                    "(for example taskpulse://tasks, taskpulse://tasks/upcoming, "
                    "taskpulse://calendar/events, taskpulse://productivity/summary, "
                    "taskpulse://tasks/{task_id}, or taskpulse://calendar/events/{event_id})."
                ),
                parameters_json_schema={
                    "type": "object",
                    "properties": {
                        "uri": {
                            "type": "string",
                            "description": "Exact MCP resource URI starting with taskpulse://",
                        }
                    },
                    "required": ["uri"],
                },
            )
        )
    return types.Tool(function_declarations=declarations)


def get_system_prompt(
    resources: list | None = None,
    templates: list | None = None,
    prompts: list | None = None,
    summary_context: str | None = None,
) -> str:
    now_ist = datetime.now(IST)
    current_datetime = now_ist.strftime("%Y-%m-%d %H:%M IST (%A)")
    reminder_hours = os.getenv("TASKPULSE_REMINDER_HOURS", "24")

    resource_lines = "\n".join(
        f"- {r.uri}: {r.description or r.name}" for r in (resources or [])
    ) or "- taskpulse://tasks, taskpulse://tasks/upcoming, taskpulse://calendar/events, taskpulse://productivity/summary"

    template_lines = "\n".join(
        f"- {t.uriTemplate}: {t.description or t.name}" for t in (templates or [])
    ) or "- taskpulse://tasks/{task_id}, taskpulse://calendar/events/{event_id}"

    prompt_lines = "\n".join(
        f"- {p.name}: {p.description or ''}" for p in (prompts or [])
    )

    extra_context = f"\nLive productivity snapshot (from MCP resource taskpulse://productivity/summary):\n{summary_context}\n" if summary_context else ""

    return f"""
You are TASKPULSE, an intelligent AI-powered personal task and reminder automation assistant.

Current date & time: {current_datetime}
Timezone: Asia/Kolkata (IST)
Default reminder lead time: {reminder_hours} hours before task deadline.

Available MCP Resources (readable via read_mcp_resource):
{resource_lines}

Available MCP Resource Templates:
{template_lines}
{f"{chr(10)}Registered MCP Prompts:{chr(10)}{prompt_lines}" if prompt_lines else ""}
{extra_context}
Instructions:
1. Understand natural-language task, reminder, and Google Calendar requests.
2. Always use the connected MCP tools (and read_mcp_resource for MCP resources) for live task and Calendar operations.
3. Convert relative dates (e.g., "today", "tomorrow", "next Monday") using the current IST date & time above, and format task due_at inputs as YYYY-MM-DD HH:MM (24-hour IST).
4. For standalone Calendar events, pass ISO-8601 IST timestamps (e.g., YYYY-MM-DDTHH:MM:SS+05:30). If duration is not specified, default to 1 hour unless ambiguous; ask if required date/time is completely missing.
5. When the user refers to a task by name or description (to complete, update, reschedule, or delete it), call list_tasks or read taskpulse://tasks first to find the exact real task_id UUID. Never invent or guess task IDs or event IDs.
6. If required information is missing (such as a deadline when creating a task, or which matching task the user meant), ask a clear follow-up question or use elicitation tools when appropriate instead of guessing.
7. Never claim a task or event operation succeeded unless the MCP tool response explicitly confirmed success=True. If an integration warning occurs, report it accurately.
8. Destructive action rule: ALWAYS ask for explicit user confirmation (naming the task or event title) before calling delete_task or delete_calendar_event. Only execute deletion after the user explicitly confirms in a subsequent turn.
9. Note that creating or updating an active future task automatically schedules an email reminder {reminder_hours} hours before its deadline (or immediately if within {reminder_hours} hours), and completing a task cancels pending reminders.
10. Respond clearly, concisely, and helpfully.
""".strip()


def _extract_resource_text(read_result: mcp_types.ReadResourceResult) -> str:
    parts = []
    for item in read_result.contents:
        if hasattr(item, "text") and item.text is not None:
            parts.append(item.text)
    return "\n".join(parts)


async def fetch_mcp_capabilities(
    *,
    transport: str | None = None,
    server_url: str | None = None,
) -> dict:
    """Connect to the TASKPULSE MCP server over stdio or Streamable HTTP and inspect capabilities."""
    chosen_transport = (transport or get_default_mcp_transport()).strip().lower()
    async with open_mcp_session(transport=chosen_transport, server_url=server_url) as session:
        tools_res = await session.list_tools()
        res_res = await session.list_resources()
        tpl_res = await session.list_resource_templates()
        prompts_res = await session.list_prompts()
        return {
            "transport": chosen_transport,
            "tools": [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "parameters": list((t.inputSchema or {}).get("properties", {}).keys()),
                }
                for t in tools_res.tools
            ],
            "resources": [
                {
                    "uri": str(r.uri),
                    "name": r.name,
                    "title": getattr(r, "title", None) or r.name,
                    "description": r.description or "",
                    "mime_type": r.mimeType,
                }
                for r in res_res.resources
            ],
            "resource_templates": [
                {
                    "uri_template": t.uriTemplate,
                    "name": t.name,
                    "title": getattr(t, "title", None) or t.name,
                    "description": t.description or "",
                    "mime_type": t.mimeType,
                }
                for t in tpl_res.resourceTemplates
            ],
            "prompts": [
                {
                    "name": p.name,
                    "title": getattr(p, "title", None) or p.name,
                    "description": p.description or "",
                    "arguments": [
                        {
                            "name": a.name,
                            "description": a.description or "",
                            "required": bool(a.required),
                        }
                        for a in (p.arguments or [])
                    ],
                }
                for p in prompts_res.prompts
            ],
        }


async def read_mcp_resource_uri(
    uri: str,
    *,
    transport: str | None = None,
    server_url: str | None = None,
) -> dict:
    """Read an MCP resource or dynamic resource template URI."""
    async with open_mcp_session(transport=transport, server_url=server_url) as session:
        result = await session.read_resource(AnyUrl(uri))
        raw_text = _extract_resource_text(result)
        try:
            parsed = json.loads(raw_text)
        except Exception:
            parsed = raw_text
        return {"success": True, "uri": uri, "data": parsed}


async def render_mcp_prompt(
    prompt_name: str,
    arguments: dict[str, str] | None = None,
    *,
    transport: str | None = None,
    server_url: str | None = None,
) -> dict:
    """Render an MCP prompt and return its messages."""
    async with open_mcp_session(transport=transport, server_url=server_url) as session:
        result = await session.get_prompt(prompt_name, arguments or {})
        messages = []
        for msg in result.messages:
            text_val = getattr(msg.content, "text", str(msg.content))
            messages.append({"role": msg.role, "content": text_val})
        return {
            "success": True,
            "prompt": prompt_name,
            "description": result.description or "",
            "messages": messages,
        }


async def process_message(
    user_message: str,
    conversation_history=None,
    prompt_name: str | None = None,
    prompt_args: dict[str, str] | None = None,
    transport: str | None = None,
    server_url: str | None = None,
    allow_sampling: bool = False,
    elicitation_responses: dict | None = None,
    elicitation_action: str = "accept",
) -> dict:
    client = get_gemini_client()
    chosen_transport = (transport or get_default_mcp_transport()).strip().lower()
    tools_used: list[dict] = []
    resources_read: list[str] = []
    notifications: list[dict] = []
    progress_events: list[dict] = []
    sampling_events: list[dict] = []
    elicitation_events: list[dict] = []

    async def logging_handler(params: mcp_types.LoggingMessageNotificationParams) -> None:
        notifications.append(
            {
                "type": "log",
                "level": str(params.level),
                "message": str(params.data),
            }
        )

    async def message_handler(message) -> None:
        if isinstance(message, mcp_types.ServerNotification):
            root = message.root
            if isinstance(root, mcp_types.ResourceUpdatedNotification):
                notifications.append({"type": "resource_updated", "uri": str(root.params.uri)})
            elif isinstance(root, mcp_types.ResourceListChangedNotification):
                notifications.append({"type": "resource_list_changed"})

    async def progress_handler(progress: float, total: float | None, message: str | None) -> None:
        progress_events.append(
            {
                "progress": progress,
                "total": total,
                "message": message or "",
            }
        )

    async with open_mcp_session(
        transport=chosen_transport,
        server_url=server_url,
        allow_sampling=allow_sampling,
        sampling_events=sampling_events,
        elicitation_responses=elicitation_responses,
        elicitation_action=elicitation_action,
        elicitation_events=elicitation_events,
        logging_callback=logging_handler,
        message_handler=message_handler,
    ) as session:
        mcp_result = await session.list_tools()

        resources_list = []
        templates_list = []
        prompts_list = []
        summary_context = None
        try:
            resources_list = (await session.list_resources()).resources
            templates_list = (await session.list_resource_templates()).resourceTemplates
            prompts_list = (await session.list_prompts()).prompts
            summary_res = await session.read_resource(AnyUrl("taskpulse://productivity/summary"))
            summary_context = _extract_resource_text(summary_res)
            resources_read.append("taskpulse://productivity/summary")
        except Exception as exc:
            logger.debug("Optional MCP metadata/resource read skipped: %s", type(exc).__name__)

        gemini_tool = convert_mcp_tools(mcp_result.tools, include_resource_reader=True)

        history = []
        for message in (conversation_history or [])[-20:]:
            role = message.get("role")
            content = message.get("content", "")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                history.append(
                    types.Content(
                        role="model" if role == "assistant" else "user",
                        parts=[types.Part.from_text(text=content[:5000])],
                    )
                )

        effective_message = user_message
        if prompt_name:
            rendered = await session.get_prompt(prompt_name, prompt_args or {})
            prompt_parts = [
                getattr(m.content, "text", str(m.content))
                for m in rendered.messages
                if m.role == "user"
            ]
            if prompt_parts:
                combined = "\n".join(prompt_parts)
                effective_message = f"{combined}\n\nAdditional user note: {user_message}" if user_message.strip() else combined

        history.append(
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=effective_message)],
            )
        )

        system_instruction = get_system_prompt(
            resources=resources_list,
            templates=templates_list,
            prompts=prompts_list,
            summary_context=summary_context,
        )

        for _ in range(8):
            response = await client.aio.models.generate_content(
                model=MODEL,
                contents=history,
                config=types.GenerateContentConfig(
                    temperature=0,
                    system_instruction=system_instruction,
                    tools=[gemini_tool],
                ),
            )

            if not response.candidates or not response.candidates[0].content:
                raise RuntimeError("Gemini returned an empty candidate response.")

            model_content = response.candidates[0].content
            history.append(model_content)

            function_calls = response.function_calls or []
            if not function_calls:
                return {
                    "success": True,
                    "transport": chosen_transport,
                    "reply": response.text or "I processed your request, but no text reply was returned.",
                    "tools_used": tools_used,
                    "resources_read": resources_read,
                    "notifications": notifications,
                    "progress_events": progress_events,
                    "sampling_events": sampling_events,
                    "elicitation_events": elicitation_events,
                }

            for function_call in function_calls:
                args = dict(function_call.args or {})
                if function_call.name == "read_mcp_resource":
                    uri_val = str(args.get("uri", "")).strip()
                    try:
                        res_data = await session.read_resource(AnyUrl(uri_val))
                        tool_output = _extract_resource_text(res_data) or "Resource returned empty content."
                        resources_read.append(uri_val)
                        tools_used.append({"name": f"resource:{uri_val}", "success": True})
                    except Exception as res_err:
                        tool_output = f"Failed to read MCP resource {uri_val}: {res_err}"
                        tools_used.append({"name": f"resource:{uri_val}", "success": False})
                else:
                    result = await session.call_tool(
                        function_call.name,
                        arguments=args,
                        progress_callback=progress_handler,
                    )
                    tool_output = "\n".join(
                        item.text for item in result.content if hasattr(item, "text")
                    ) or "The MCP tool returned no text."

                    if result.isError:
                        tool_output = f"Tool execution failed: {tool_output}"

                    tools_used.append(
                        {
                            "name": function_call.name,
                            "success": not bool(result.isError),
                        }
                    )

                history.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=function_call.name,
                                response={"result": tool_output},
                            )
                        ],
                    )
                )

        raise RuntimeError("Maximum tool-calling iterations reached.")
