import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import mcp.types as mcp_types
from google.genai import types
from pydantic import AnyUrl

from app.agent_service import (
    _extract_resource_text,
    convert_mcp_tools,
    get_default_mcp_server_url,
    get_default_mcp_transport,
    get_system_prompt,
    open_mcp_session,
)
from services.gemini_client import MODEL, get_gemini_client


def _interactive_sampling_approval(params: mcp_types.CreateMessageRequestParams) -> bool:
    first_msg = params.messages[0] if params.messages else None
    preview = getattr(first_msg.content, "text", "")[:160] if first_msg else ""
    print(f"\n[MCP Sampling Request] Max tokens: {params.maxTokens}")
    print(f"Prompt preview: {preview}...")
    answer = input("Approve AI generation via Gemini? [y/N]: ").strip().lower()
    return answer in ("y", "yes")


def _interactive_elicitation(params) -> mcp_types.ElicitResult:
    print(f"\n[MCP Elicitation] {getattr(params, 'message', 'Input requested:')}")
    print("Type 'cancel' to cancel or 'decline' to decline at any prompt.")
    schema = getattr(params, "requestedSchema", None) or {}
    props = schema.get("properties", {}) if isinstance(schema, dict) else {}
    required = set(schema.get("required", []) if isinstance(schema, dict) else [])
    content = {}

    for name, spec in props.items():
        desc = spec.get("description", name)
        ptype = spec.get("type", "string")
        req_mark = " *" if name in required else ""
        default_val = spec.get("default")
        raw = input(f"  {name}{req_mark} ({desc}): ").strip()
        if raw.lower() == "cancel":
            return mcp_types.ElicitResult(action="cancel")
        if raw.lower() == "decline":
            return mcp_types.ElicitResult(action="decline")
        if not raw and default_val is not None:
            content[name] = default_val
        elif ptype == "boolean":
            content[name] = raw.lower() in ("y", "yes", "true", "1")
        elif ptype == "integer":
            try:
                content[name] = int(raw)
            except ValueError:
                print(f"Invalid integer for {name}; cancelling elicitation.")
                return mcp_types.ElicitResult(action="cancel")
        else:
            content[name] = raw

    return mcp_types.ElicitResult(action="accept", content=content)


async def main(transport: str | None = None, server_url: str | None = None):
    client = get_gemini_client()
    chosen_transport = transport or get_default_mcp_transport()
    chosen_url = server_url or get_default_mcp_server_url()

    async def on_log(params: mcp_types.LoggingMessageNotificationParams) -> None:
        print(f"[MCP Log:{params.level}] {params.data}")

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        print(f"[MCP Progress {progress}/{total or '?'}] {message or ''}")

    async with open_mcp_session(
        transport=chosen_transport,
        server_url=chosen_url,
        sampling_approval_fn=_interactive_sampling_approval,
        interactive_elicitation_fn=_interactive_elicitation,
        logging_callback=on_log,
    ) as session:
        mcp_result = await session.list_tools()
        resources = (await session.list_resources()).resources
        templates = (await session.list_resource_templates()).resourceTemplates
        prompts = (await session.list_prompts()).prompts
        gemini_tool = convert_mcp_tools(mcp_result.tools, include_resource_reader=True)

        print("\n================================")
        print("       TASKPULSE AGENT")
        print("================================")
        print(f"Transport: {chosen_transport}")
        print(
            f"Connected {len(mcp_result.tools)} tools, {len(resources)} resources, "
            f"{len(templates)} templates, {len(prompts)} prompts ({MODEL})."
        )
        print("Commands: '/resources', '/prompts', or 'exit'.\n")

        history = []
        while True:
            user_input = input("You: ").strip()
            if user_input.lower() == "exit":
                print("TASKPULSE stopped.")
                break
            if not user_input:
                continue
            if user_input == "/resources":
                for r in resources:
                    print(f" - {r.uri}: {r.description}")
                for t in templates:
                    print(f" - {t.uriTemplate}: {t.description}")
                print()
                continue
            if user_input == "/prompts":
                for p in prompts:
                    print(f" - {p.name}: {p.description}")
                print()
                continue

            history.append(
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=user_input)],
                )
            )

            try:
                sys_prompt = get_system_prompt(resources=resources, templates=templates, prompts=prompts)
                for _ in range(8):
                    response = await client.aio.models.generate_content(
                        model=MODEL,
                        contents=history,
                        config=types.GenerateContentConfig(
                            temperature=0,
                            system_instruction=sys_prompt,
                            tools=[gemini_tool],
                        ),
                    )
                    if not response.candidates or not response.candidates[0].content:
                        print("\nTASKPULSE: No response returned.\n")
                        break

                    model_content = response.candidates[0].content
                    history.append(model_content)
                    function_calls = response.function_calls or []

                    if not function_calls:
                        print("\nTASKPULSE:", response.text or "I couldn't generate a response.", "\n")
                        break

                    for function_call in function_calls:
                        args = dict(function_call.args or {})
                        if function_call.name == "read_mcp_resource":
                            uri_val = str(args.get("uri", ""))
                            res = await session.read_resource(AnyUrl(uri_val))
                            tool_output = _extract_resource_text(res)
                        else:
                            print(f"\nExecuting MCP tool: {function_call.name}")
                            result = await session.call_tool(
                                function_call.name,
                                arguments=args,
                                progress_callback=on_progress,
                            )
                            tool_output = "\n".join(
                                item.text for item in result.content if hasattr(item, "text")
                            ) or "The MCP tool returned no text."
                            if result.isError:
                                tool_output = f"Tool execution failed: {tool_output}"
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
            except Exception as error:
                print("\nError:", type(error).__name__, "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TASKPULSE Interactive CLI Agent")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default=None)
    parser.add_argument("--url", default=None)
    cli_args = parser.parse_args()
    asyncio.run(main(transport=cli_args.transport, server_url=cli_args.url))
