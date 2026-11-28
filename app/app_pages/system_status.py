import streamlit as st

from app.ui_helpers import (
    api_request,
    format_ist,
    get_cached_mcp_capabilities,
    get_cached_status,
    get_token_digest,
    status_pill_html,
)

st.title("System Status", icon=":material/monitor_heart:")
st.caption("Live verified health checks across all TASKPULSE services and MCP protocol capabilities.")

if st.button("Run live health check", type="primary", icon=":material/refresh:"):
    get_cached_status.clear()
    get_cached_mcp_capabilities.clear()
    st.rerun()

with st.spinner("Running live health checks across FastAPI, Supabase, Gemini, MCP, Google APIs, and Worker..."):
    status_ok, status_data = get_cached_status(get_token_digest())
    info_ok, info_data = api_request("GET", "/api/info")
    caps_ok, caps_data = get_cached_mcp_capabilities(get_token_digest())

if not status_ok:
    st.error(f"FastAPI backend is unreachable or returned an error: {status_data}")
else:
    services = status_data.get("services", {})
    checked_at = status_data.get("checked_at")
    if checked_at:
        st.caption(f"Last verified: {format_ist(checked_at)}")

    service_rows = [
        ("FastAPI Backend", "fastapi", ":material/api:"),
        ("Supabase PostgreSQL", "database", ":material/database:"),
        ("Gemini AI", "gemini", ":material/auto_awesome:"),
        ("MCP Server", "mcp", ":material/hub:"),
        ("Google Calendar", "calendar", ":material/calendar_month:"),
        ("Gmail API", "gmail", ":material/mail:"),
        ("Reminder Worker", "reminder_worker", ":material/notifications_active:"),
    ]

    with st.grid(2, gap="medium"):
        for title, key, icon in service_rows:
            state = services.get(key, {"status": "Unknown", "message": "No check result available."})
            label = state.get("status", "Unknown")
            tone = "green" if label == "Connected" else "red" if label == "Disconnected" else "orange"
            with st.container(border=True, height="stretch"):
                h1, h2 = st.columns([3, 1.3], vertical_alignment="center")
                h1.subheader(title, icon=icon)
                h2.html(status_pill_html(label, tone))
                st.write(state.get("message", ""))

    st.space("small")

    if caps_ok:
        with st.container(border=True):
            st.subheader("MCP Server Protocol Capabilities", icon=":material/hub:")
            c1, c2, c3, c4 = st.columns(4, gap="small")
            c1.metric("MCP Tools", len(caps_data.get("tools", [])), border=True)
            c2.metric("Resources", len(caps_data.get("resources", [])), border=True)
            c3.metric("Templates", len(caps_data.get("resource_templates", [])), border=True)
            c4.metric("Prompts", len(caps_data.get("prompts", [])), border=True)
            st.caption("Supported Transports: `stdio` (subprocess) · `streamable-http` (`/mcp` ASGI endpoint)")
            st.caption("Supported Interactive Capabilities: Sampling (`sampling/createMessage`) · Elicitation (`elicitation/create`) · Progress & Resource Notifications")

            det_l, det_r = st.columns(2, gap="medium")
            with det_l:
                st.markdown("**Resources & Templates**")
                for r in caps_data.get("resources", []):
                    st.caption(f"• `{r['uri']}` — {r.get('description', '')}")
                for t in caps_data.get("resource_templates", []):
                    st.caption(f"• `{t['uri_template']}` — {t.get('description', '')}")
            with det_r:
                st.markdown("**MCP Prompts**")
                for p in caps_data.get("prompts", []):
                    args = ", ".join(a["name"] for a in p.get("arguments", []))
                    st.caption(f"• `{p['name']}({args})` — {p.get('description', '')}")

    st.space("small")
    with st.container(border=True):
        st.subheader("Security & Runtime Configuration", icon=":material/security:")
        auth_enabled = bool(info_data.get("auth_enabled")) if info_ok else False
        st.write(
            f"**API Bearer Authentication:** {'Enabled (`TASKPULSE_API_TOKEN` configured)' if auth_enabled else 'Local development mode (no API token set)'}"
        )
        st.caption("Secrets, database URLs, and OAuth tokens are excluded from all API responses and UI views.")
