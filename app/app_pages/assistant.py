import json

import streamlit as st

from app.ui_helpers import (
    PAGE_PATHS,
    api_request,
    get_cached_mcp_capabilities,
    get_token_digest,
    run_chat_turn,
)

st.title("AI Assistant", icon=":material/auto_awesome:")
st.caption("Natural-language automation with Gemini AI, 9 MCP tools, live Supabase MCP resources, and reusable MCP prompts.")

SUGGESTIONS = {
    ":blue[:material/add_task:] Create task tomorrow 6 PM": "Create a task to complete my AI project tomorrow at 6 PM",
    ":violet[:material/checklist:] Show pending tasks": "Show my pending tasks",
    ":red[:material/warning:] Show overdue tasks": "Show my overdue tasks",
    ":green[:material/calendar_month:] Show upcoming events": "Show my upcoming events",
}

caps_ok, caps_data = get_cached_mcp_capabilities(get_token_digest())
prompts_meta = caps_data.get("prompts", []) if caps_ok else []
resources_meta = caps_data.get("resources", []) if caps_ok else []
templates_meta = caps_data.get("resource_templates", []) if caps_ok else []

header_l, header_r = st.columns([4, 1], vertical_alignment="center")
with header_l:
    if caps_ok:
        st.caption(
            f"Connected MCP capabilities: {len(caps_data.get('tools', []))} tools · "
            f"{len(resources_meta)} resources · {len(templates_meta)} templates · {len(prompts_meta)} prompts"
        )
    else:
        st.caption("Connected tools: task lifecycle + Google Calendar CRUD via MCP stdio.")
with header_r:
    if st.button("Clear chat", icon=":material/delete_sweep:", width="stretch"):
        st.session_state.messages = []
        st.rerun()

# Interactive MCP Prompt Launcher & Live Resource Inspector
mcp_tools_row = st.expander("Run MCP Prompts & Inspect Live MCP Resources", icon=":material/hub:", on_change="rerun")
if mcp_tools_row.open:
    with mcp_tools_row:
        p_col, r_col = st.columns(2, gap="medium")
        with p_col:
            st.markdown("**MCP Prompts**")
            if not prompts_meta:
                st.caption("MCP prompt metadata is unavailable while the backend is offline.")
            else:
                prompt_map = {p["name"]: p for p in prompts_meta}
                chosen_prompt = st.selectbox(
                    "Select MCP prompt",
                    list(prompt_map.keys()),
                    format_func=lambda n: prompt_map[n].get("title") or n,
                    key="mcp_prompt_select",
                )
                prompt_info = prompt_map[chosen_prompt]
                st.caption(prompt_info.get("description", ""))
                arg_values = {}
                for arg in prompt_info.get("arguments", []):
                    default_hint = "today" if "date" in arg["name"] or "horizon" in arg["name"] else "this week"
                    arg_values[arg["name"]] = st.text_input(
                        f"Argument: `{arg['name']}`" + (" *" if arg.get("required") else ""),
                        value=default_hint,
                        key=f"mcp_arg_{chosen_prompt}_{arg['name']}",
                    )
                if st.button("Execute MCP Prompt with Gemini", type="primary", width="stretch", key="run_mcp_prompt_btn"):
                    with st.status(":shimmer[Rendering MCP prompt and running Gemini...]", type="compact") as status:
                        ok, reply, meta = run_chat_turn(
                            "",
                            prompt_name=chosen_prompt,
                            prompt_args=arg_values,
                        )
                        status.update(
                            label="MCP Prompt completed" if ok else "MCP Prompt failed",
                            state="complete" if ok else "error",
                        )
                    if ok:
                        st.rerun()
                    else:
                        st.error(reply)

        with r_col:
            st.markdown("**Live MCP Resources & Templates**")
            static_uris = [r["uri"] for r in resources_meta] or [
                "taskpulse://tasks",
                "taskpulse://tasks/upcoming",
                "taskpulse://calendar/events",
                "taskpulse://productivity/summary",
            ]
            uri_choice = st.selectbox("Select static resource URI", static_uris, key="mcp_res_uri_select")
            custom_uri = st.text_input(
                "Or enter dynamic template URI (optional)",
                placeholder="e.g. taskpulse://tasks/<task_uuid>",
                key="mcp_res_custom_uri",
            )
            if st.button("Read MCP Resource", width="stretch", key="read_mcp_res_btn"):
                target_uri = custom_uri.strip() or uri_choice
                ok, res_payload = api_request("GET", "/api/mcp/resources", params={"uri": target_uri}, timeout=20)
                if ok:
                    st.json(res_payload.get("data"))
                else:
                    st.error(str(res_payload))

for msg in st.session_state.messages:
    avatar = ":material/smart_toy:" if msg["role"] == "assistant" else ":material/person:"
    with st.chat_message(msg["role"], avatar=avatar):
        st.write(msg["content"])
        meta_parts = []
        tools = msg.get("tools_used") or []
        if tools:
            meta_parts.append("Tools: " + ", ".join(f"`{t['name']}`" for t in tools))
        resources = msg.get("resources_read") or []
        if resources:
            meta_parts.append("Resources: " + ", ".join(f"`{u}`" for u in resources))
        prog = msg.get("progress_events") or []
        if prog:
            meta_parts.append(f"Progress updates: {len(prog)}")
        notifs = msg.get("notifications") or []
        if notifs:
            meta_parts.append(f"MCP notifications: {len(notifs)}")
        if meta_parts:
            st.caption(" · ".join(meta_parts))

suggestions_slot = st.empty()
selected_chip = None
if not st.session_state.messages:
    with suggestions_slot.container():
        st.markdown("**Try asking:**")
        selected_chip = st.pills(
            "Suggested prompts",
            list(SUGGESTIONS.keys()),
            label_visibility="collapsed",
            key="assistant_starter_pills",
        )

prompt = st.chat_input(
    "Ask TASKPULSE to create, update, complete, schedule, or list tasks...",
    key="assistant_chat_input",
    submit_mode="disable",
)
pending_prompt = st.session_state.pop("pending_chat_prompt", None)

active_prompt = prompt or pending_prompt or (SUGGESTIONS[selected_chip] if selected_chip else None)

if active_prompt:
    suggestions_slot.empty()
    with st.chat_message("user", avatar=":material/person:"):
        st.write(active_prompt)
    with st.chat_message("assistant", avatar=":material/smart_toy:"):
        with st.status(":shimmer[Working with Gemini and MCP server...]", type="compact") as status:
            ok, reply, meta = run_chat_turn(active_prompt)
            tools = meta.get("tools_used", [])
            status.update(
                label=f"Done ({len(tools)} MCP call(s))" if ok else "Request failed",
                state="complete" if ok else "error",
            )
        if ok:
            st.write(reply)
        else:
            st.error(reply)
    st.rerun()

with st.expander("Supported workflows & confirmation guardrails", icon=":material/help:"):
    st.markdown(
        """
        - **Create:** *"Create a task to complete my project tomorrow at 6 PM."* (Syncs Google Calendar & schedules email reminder)
        - **Read:** *"Show my pending tasks"* / *"Show my overdue tasks"* / *"Show my upcoming events"*
        - **Update:** *"Update my AI project priority to high"* / *"Change deadline to tomorrow at 8 PM"*
        - **Complete:** *"Mark my assignment as completed"* (Cancels pending email reminders)
        - **Safe Delete:** *"Delete my test task"* (Requires explicit confirmation before deleting)
        """
    )
    if st.button("Back to Dashboard", icon=":material/arrow_back:"):
        st.switch_page(PAGE_PATHS["Dashboard"])
