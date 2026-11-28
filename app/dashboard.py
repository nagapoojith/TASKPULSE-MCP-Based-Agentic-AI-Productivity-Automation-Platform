import os
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.ui_helpers import (
    ASSETS_DIR,
    IST,
    PAGE_PATHS,
    api_request,
    fetch_list,
    fetch_tasks,
    format_ist_relative,
    get_active_api_token,
    get_api_data,
    get_default_user_name,
    get_token_digest,
    inject_light_theme_css,
    parse_ist,
    refresh_data,
)

st.set_page_config(
    page_title="TASKPULSE — AI-Powered Task & Reminder Automation",
    page_icon=str(ASSETS_DIR / "taskpulse_icon.png"),
    layout="wide",
    initial_sidebar_state="expanded",
)

inject_light_theme_css()
st.logo(
    str(ASSETS_DIR / "taskpulse_logo.png"),
    size="large",
    icon_image=str(ASSETS_DIR / "taskpulse_icon.png"),
)

if "messages" not in st.session_state:
    st.session_state.messages = []
if "dashboard_search" not in st.session_state:
    st.session_state.dashboard_search = ""
if "tasks_search" not in st.session_state:
    st.session_state.tasks_search = ""
if "user_display_name" not in st.session_state:
    st.session_state.user_display_name = get_default_user_name()
if "overview_range" not in st.session_state:
    st.session_state.overview_range = "7D"
if "auth_required" not in st.session_state:
    st.session_state.auth_required = False
if "session_locked" not in st.session_state:
    st.session_state.session_locked = False

pages = [
    st.Page(
        PAGE_PATHS["Dashboard"],
        title="Dashboard",
        icon=":material/home:",
        default=True,
        help="Productivity overview with live KPIs, analytics, calendar sync, system health, and embedded AI assistant.",
    ),
    st.Page(
        PAGE_PATHS["AI Assistant"],
        title="AI Assistant",
        icon=":material/auto_awesome:",
        help="Chat in natural language with Gemini AI, MCP tools, resources, and reusable prompts.",
    ),
    st.Page(
        PAGE_PATHS["Tasks"],
        title="Tasks",
        icon=":material/checklist:",
        help="Create, search, filter, sort, update, complete, and delete tasks synchronized with Calendar and reminders.",
    ),
    st.Page(
        PAGE_PATHS["Calendar"],
        title="Calendar",
        icon=":material/calendar_month:",
        help="View and manage Google Calendar events and task-linked schedule items.",
    ),
    st.Page(
        PAGE_PATHS["Email Activity"],
        title="Email Activity",
        icon=":material/mail:",
        help="Inspect Gmail reminder delivery logs, scheduled reminders, and recent mailbox activity.",
    ),
    st.Page(
        PAGE_PATHS["System Status"],
        title="System Status",
        icon=":material/monitor_heart:",
        help="Verify live health checks across FastAPI, Supabase, Gemini AI, MCP Server, Gmail, Calendar, and Worker.",
    ),
]

current_page = st.navigation(pages, position="sidebar", expanded=True)

if st.session_state.get("session_locked") or st.session_state.get("auth_required"):
    with st.sidebar:
        st.html(
            '<div class="tp-sidebar-promo">'
            '<div><strong>Be More Productive with TASKPULSE</strong></div>'
            '<small>AI-Powered Task &amp; Reminder Automation</small>'
            "</div>"
        )
    st.title("TASKPULSE Workspace Access", icon=":material/lock:")
    st.caption("AI-Powered Task & Reminder Automation · Stay on track. Never miss a moment.")
    with st.container(border=True):
        st.subheader("Sign in with API Access Token")
        st.write("The backend requires a valid API authentication token (`TASKPULSE_API_TOKEN`).")
        with st.form("auth_unlock_form"):
            token_input = st.text_input("API Access Token", type="password", placeholder="Enter Bearer token")
            unlock_btn = st.form_submit_button("Unlock workspace", type="primary", icon=":material/login:")
        if unlock_btn:
            if not token_input.strip():
                st.error("Please enter an API token.")
            else:
                st.session_state["api_token"] = token_input.strip()
                st.session_state["session_locked"] = False
                st.session_state["auth_required"] = False
                refresh_data()
                ok, info = api_request("GET", "/api/info")
                if ok:
                    st.toast("Workspace unlocked.", icon=":material/check_circle:")
                    st.rerun()
                else:
                    st.session_state["auth_required"] = True
                    st.error(f"Authentication failed: {info}")
    st.stop()

with st.sidebar:
    st.space("stretch")
    st.html(
        '<div class="tp-sidebar-promo">'
        '<div><strong>Be More Productive</strong></div>'
        '<small>Automate tasks, Google Calendar, and reminders with Gemini AI + MCP.</small>'
        "</div>"
    )
    if st.button("Get Started with AI", key="sidebar_ai_cta", width="stretch", type="primary", icon=":material/rocket_launch:"):
        st.switch_page(PAGE_PATHS["AI Assistant"])
    if st.button("Refresh live data", key="sidebar_refresh_btn", width="stretch", icon=":material/refresh:"):
        refresh_data()
        st.rerun()

_, _ = get_api_data("/health", get_token_digest())
tasks, task_error = fetch_tasks()
if st.session_state.get("auth_required"):
    st.rerun()
reminders, _ = fetch_list("/api/reminders", "reminders")
now_ist = datetime.now(IST)

overdue_alerts = [
    t for t in tasks
    if t.get("status") != "completed" and (due := parse_ist(t.get("due_at"))) and due < now_ist
]
failed_reminders = [r for r in reminders if r.get("sent_status") == "failed"]
alert_count = len(overdue_alerts) + len(failed_reminders)

search_col, bell_col, user_col = st.columns([6.3, 0.9, 1.9], vertical_alignment="center")

with search_col:
    with st.form("global_search_form", border=False):
        input_col, go_col = st.columns([5.2, 1.4], vertical_alignment="bottom")
        query = input_col.text_input(
            "Global search",
            placeholder="Search tasks, events, or ask AI...",
            label_visibility="collapsed",
        )
        submitted_search = go_col.form_submit_button("Search", width="stretch", icon=":material/search:")
    if submitted_search and query.strip():
        cleaned = query.strip()
        st.session_state.dashboard_search = cleaned
        st.session_state.tasks_search = cleaned
        command_prefixes = (
            "show ", "list ", "create ", "add ", "set ", "complete ",
            "update ", "delete ", "remind ", "schedule ", "mark ", "check ",
        )
        if cleaned.lower().startswith(command_prefixes):
            st.session_state.pending_chat_prompt = cleaned
            st.switch_page(PAGE_PATHS["AI Assistant"])
        else:
            st.switch_page(PAGE_PATHS["Tasks"])

with bell_col:
    with st.popover(f"{alert_count}", icon=":material/notifications:", width="stretch"):
        st.markdown("**Alerts**")
        if alert_count == 0:
            st.caption("No overdue tasks or failed reminders.")
        else:
            for t in overdue_alerts[:4]:
                st.warning(f"Overdue: {t.get('title')} ({format_ist_relative(t.get('due_at'), now_ist)})")
            for r in failed_reminders[:3]:
                st.error(f"Failed email: {r.get('task_title') or 'Task'}")
        if st.button("View Tasks", key="bell_tasks_btn", width="stretch"):
            st.switch_page(PAGE_PATHS["Tasks"])

with user_col:
    user_name = st.session_state.user_display_name
    with st.popover(user_name, icon=":material/account_circle:", width="stretch"):
        st.markdown(f"**{user_name}**")
        st.caption("Timezone: Asia/Kolkata (IST)")
        if get_active_api_token() or os.getenv("TASKPULSE_API_TOKEN", "").strip():
            if st.button("Lock Session", key="profile_lock_btn", width="stretch", icon=":material/logout:"):
                st.session_state["api_token"] = ""
                st.session_state["session_locked"] = True
                refresh_data()
                st.rerun()

if task_error:
    st.error(f"Could not connect to TASKPULSE backend: {task_error}")

current_page.run()
