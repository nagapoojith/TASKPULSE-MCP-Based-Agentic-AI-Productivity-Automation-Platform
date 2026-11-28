import hashlib
import html
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env")

API_URL = os.getenv("TASKPULSE_API_URL", "http://127.0.0.1:8000").rstrip("/")
IST = ZoneInfo("Asia/Kolkata")
ASSETS_DIR = Path(__file__).resolve().parent / "assets"

PAGE_PATHS = {
    "Dashboard": "app_pages/overview.py",
    "AI Assistant": "app_pages/assistant.py",
    "Tasks": "app_pages/tasks.py",
    "Calendar": "app_pages/calendar_page.py",
    "Email Activity": "app_pages/email_activity.py",
    "System Status": "app_pages/system_status.py",
}


def get_default_user_name() -> str:
    explicit = os.getenv("TASKPULSE_USER_NAME", "").strip()
    if explicit:
        return explicit
    return "NAGA POOJITH"


def get_active_api_token() -> str:
    session_token = str(st.session_state.get("api_token") or "").strip()
    if session_token:
        return session_token
    return os.getenv("TASKPULSE_API_TOKEN", "").strip()


def get_token_digest() -> str:
    token = get_active_api_token()
    if not token:
        return "anon"
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def get_auth_headers() -> dict[str, str]:
    token = get_active_api_token()
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def api_request(method: str, path: str, *, timeout: int = 10, **kwargs):
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.update(get_auth_headers())
    try:
        response = requests.request(
            method,
            f"{API_URL}{path}",
            timeout=timeout,
            headers=headers,
            **kwargs,
        )
        try:
            body = response.json()
        except requests.exceptions.JSONDecodeError:
            body = {"message": response.text or "The server returned no JSON response."}
        if 200 <= response.status_code < 300:
            st.session_state["auth_required"] = False
            return True, body
        if response.status_code == 401:
            st.session_state["auth_required"] = True
        message = body.get("detail", body) if isinstance(body, dict) else body
        return False, message
    except requests.RequestException as error:
        return False, f"Cannot reach backend API: {type(error).__name__}"


@st.cache_data(ttl=15, show_spinner=False)
def get_api_data(path: str, token_digest: str = ""):
    return api_request("GET", path)


@st.cache_data(ttl=60, show_spinner=False)
def get_cached_status(token_digest: str = ""):
    return api_request("GET", "/api/status", timeout=20)


@st.cache_data(ttl=120, show_spinner=False)
def get_cached_mcp_capabilities(token_digest: str = ""):
    return api_request("GET", "/api/mcp/capabilities", timeout=20)


def fetch_tasks():
    success, result = get_api_data("/tasks", get_token_digest())
    if not success:
        return [], result
    return result.get("tasks", []), None


def fetch_list(path: str, key: str):
    success, result = get_api_data(path, get_token_digest())
    if not success:
        return [], result
    return result.get(key, []), None


def refresh_data():
    st.cache_data.clear()


def parse_ist(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=IST)
        return parsed.astimezone(IST)
    except (TypeError, ValueError):
        return None


def format_ist(value) -> str:
    parsed = parse_ist(value)
    if not parsed:
        return "Not available" if not value else str(value)
    return parsed.strftime("%b %d, %Y · %I:%M %p IST")


def format_ist_relative(value, now: datetime | None = None) -> str:
    parsed = parse_ist(value)
    if not parsed:
        return "No date"
    ref = now or datetime.now(IST)
    today = ref.date()
    if parsed.date() == today:
        return f"Today · {parsed.strftime('%I:%M %p')}"
    if parsed.date() == today + timedelta(days=1):
        return f"Tomorrow · {parsed.strftime('%I:%M %p')}"
    if parsed.date() == today - timedelta(days=1):
        return f"Yesterday · {parsed.strftime('%I:%M %p')}"
    return parsed.strftime("%b %d · %I:%M %p")


def compute_task_metrics(tasks: list[dict], now: datetime | None = None) -> dict:
    ref = now or datetime.now(IST)
    counts = {
        "total": len(tasks),
        "completed": 0,
        "pending": 0,
        "in_progress": 0,
        "overdue": 0,
        "upcoming": 0,
        "high": 0,
        "medium": 0,
        "low": 0,
    }

    today = ref.date()
    day_keys = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    series = {
        "total": [0] * 7,
        "completed": [0] * 7,
        "pending": [0] * 7,
        "overdue": [0] * 7,
        "upcoming": [0] * 7,
    }
    day_index = {d: i for i, d in enumerate(day_keys)}

    for task in tasks:
        status = str(task.get("status") or "pending").lower()
        priority = str(task.get("priority") or "medium").lower()
        due = parse_ist(task.get("due_at"))
        created = parse_ist(task.get("created_at"))
        updated = parse_ist(task.get("updated_at")) or created

        if status in ("completed", "pending", "in_progress"):
            counts[status] += 1
        if priority in ("high", "medium", "low"):
            counts[priority] += 1

        is_overdue = bool(status != "completed" and due and due < ref)
        is_upcoming = bool(status != "completed" and due and due >= ref)
        if is_overdue:
            counts["overdue"] += 1
        elif is_upcoming:
            counts["upcoming"] += 1

        if created and created.date() in day_index:
            idx = day_index[created.date()]
            series["total"][idx] += 1
            if status == "pending":
                series["pending"][idx] += 1
        if status == "completed" and updated and updated.date() in day_index:
            series["completed"][day_index[updated.date()]] += 1
        if due and due.date() in day_index:
            idx = day_index[due.date()]
            if is_overdue:
                series["overdue"][idx] += 1
            elif is_upcoming:
                series["upcoming"][idx] += 1

    counts["series"] = series
    counts["completion_rate"] = round((counts["completed"] / counts["total"]) * 100) if counts["total"] else 0
    return counts


def build_overview_timeseries(tasks: list[dict], days: int, now: datetime | None = None) -> pd.DataFrame:
    ref = now or datetime.now(IST)
    today = ref.date()
    date_list = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    scheduled_map = {d: 0 for d in date_list}
    completed_map = {d: 0 for d in date_list}

    for task in tasks:
        due = parse_ist(task.get("due_at"))
        created = parse_ist(task.get("created_at"))
        updated = parse_ist(task.get("updated_at")) or created
        status = str(task.get("status") or "").lower()

        if due and due.date() in scheduled_map:
            scheduled_map[due.date()] += 1
        elif created and created.date() in scheduled_map:
            scheduled_map[created.date()] += 1

        if status == "completed" and updated and updated.date() in completed_map:
            completed_map[updated.date()] += 1

    label_fmt = "%a" if days <= 7 else "%b %d"
    rows = [
        {
            "Date": d.strftime(label_fmt),
            "Scheduled": scheduled_map[d],
            "Completed": completed_map[d],
        }
        for d in date_list
    ]
    return pd.DataFrame(rows)


def run_chat_turn(
    prompt: str,
    *,
    prompt_name: str | None = None,
    prompt_args: dict[str, str] | None = None,
) -> tuple[bool, str, dict]:
    history = list(st.session_state.messages[-12:])
    display_prompt = prompt.strip() or f"Run MCP prompt: {prompt_name}"
    st.session_state.messages.append({"role": "user", "content": display_prompt})

    payload = {"message": prompt, "history": history}
    if prompt_name:
        payload["prompt_name"] = prompt_name
        payload["prompt_args"] = prompt_args or {}

    success, result = api_request(
        "POST",
        "/chat",
        json=payload,
        timeout=90,
    )
    if success:
        reply = result.get("response") or result.get("message") or "The backend returned an empty reply."
        meta = {
            "tools_used": result.get("tools_used") or [],
            "resources_read": result.get("resources_read") or [],
            "notifications": result.get("notifications") or [],
            "progress_events": result.get("progress_events") or [],
        }
        st.session_state.messages.append(
            {"role": "assistant", "content": reply, **meta}
        )
        refresh_data()
        return True, reply, meta

    if st.session_state.messages and st.session_state.messages[-1].get("content") == display_prompt:
        st.session_state.messages.pop()
    return False, str(result), {}


def status_pill_html(label: str, tone: str) -> str:
    colors = {
        "green": ("#DCFCE7", "#15803D", "#BBF7D0"),
        "orange": ("#FEF3C7", "#B45309", "#FDE68A"),
        "red": ("#FEE2E2", "#B91C1C", "#FECACA"),
        "blue": ("#DBEAFE", "#1D4ED8", "#BFDBFE"),
        "purple": ("#EDE9FE", "#5B21B6", "#DDD6FE"),
        "gray": ("#F1F5F9", "#475569", "#E2E8F0"),
    }
    bg, fg, bd = colors.get(tone, colors["gray"])
    return (
        f'<span style="display:inline-flex;align-items:center;padding:3px 10px;'
        f'border-radius:999px;font-size:0.74rem;font-weight:600;white-space:nowrap;'
        f'background:{bg};color:{fg};border:1px solid {bd};">'
        f"{html.escape(label)}</span>"
    )


def inject_light_theme_css() -> None:
    st.html(r"""
<style>
[data-testid="stAppViewContainer"] {
  background:
    radial-gradient(ellipse 68% 42% at 92% 0%, rgba(109, 74, 255, 0.11), transparent 62%),
    radial-gradient(ellipse 52% 36% at 70% 8%, rgba(59, 130, 246, 0.08), transparent 58%),
    #F7F8FF;
}
[data-testid="stSidebar"] {
  background: linear-gradient(180deg, #181C3E 0%, #141836 100%);
}
[data-testid="stSidebarHeader"] {
  height: auto !important;
  min-height: 0 !important;
  max-height: none !important;
  overflow: visible !important;
  flex-wrap: wrap !important;
  align-items: center !important;
  padding: 0.95rem 0.95rem 0.8rem 0.95rem !important;
  margin-bottom: 0.2rem !important;
  border-bottom: 1px solid rgba(165, 180, 252, 0.18);
}
[data-testid="stSidebarHeader"] a,
[data-testid="stSidebarHeader"] > div:first-child {
  flex: 1 1 auto !important;
  max-width: calc(100% - 2.1rem) !important;
  height: auto !important;
}
[data-testid="stLogo"],
[data-testid="stSidebarLogo"] {
  height: 3.35rem !important;
  max-height: 3.35rem !important;
  width: auto !important;
  max-width: 100% !important;
  object-fit: contain !important;
}
[data-testid="stSidebarHeader"]::after {
  content: "AI-Powered Task & Reminder Automation\AStay on track. Never miss a moment.";
  white-space: pre-line;
  display: block;
  width: 100%;
  font-size: 0.78rem;
  font-weight: 500;
  color: #C7D2FE;
  line-height: 1.45;
  margin-top: 0.45rem;
}
[data-testid="stSidebarNav"] {
  padding-top: 0.75rem !important;
  padding-bottom: 0.65rem !important;
}
[data-testid="stSidebar"] [data-testid="stSidebarNavLink"] {
  border-radius: 10px;
  padding: 0.72rem 0.95rem !important;
  margin: 0.34rem 0.5rem !important;
  color: #E2E8F0;
  font-size: 0.94rem;
}
[data-testid="stSidebar"] [data-testid="stSidebarNavLink"]:hover {
  background: rgba(165, 180, 252, 0.14);
  color: #FFFFFF;
}
[data-testid="stSidebar"] [data-testid="stSidebarNavLink"][aria-current="page"] {
  background: linear-gradient(90deg, #6D4AFF 0%, #4F46E5 100%);
  color: #FFFFFF;
  font-weight: 600;
  box-shadow: 0 6px 16px rgba(109, 74, 255, 0.34);
}
.tp-sidebar-promo {
  background: linear-gradient(145deg, rgba(109, 74, 255, 0.28), rgba(55, 48, 163, 0.45));
  border: 1px solid rgba(165, 180, 252, 0.26);
  border-radius: 14px;
  padding: 0.9rem;
  color: #F8FAFC;
  text-align: center;
  margin-top: 0.35rem;
  margin-bottom: 0.6rem;
}
.tp-sidebar-promo small {
  color: #C7D2FE;
  display: block;
  margin-top: 0.25rem;
  font-size: 0.75rem;
  line-height: 1.35;
}
.st-key-card_overview,
.st-key-card_distribution,
.st-key-card_upcoming_tasks,
.st-key-card_upcoming_reminders,
.st-key-card_calendar_sync,
.st-key-card_system_status,
.st-key-card_recent_activity,
.st-key-card_ai_assistant,
.st-key-date_pill {
  background: #FFFFFF;
  border: 1px solid #E5E8F6;
  border-radius: 16px;
  box-shadow: 0 4px 18px rgba(55, 48, 163, 0.05);
}
.st-key-kpi_total,
.st-key-kpi_completed,
.st-key-kpi_pending,
.st-key-kpi_overdue,
.st-key-kpi_upcoming {
  background: #FFFFFF !important;
  border: 1px solid #DDE3F4 !important;
  border-radius: 16px !important;
  padding: 0.95rem 1rem 0.85rem 1rem !important;
  overflow: hidden !important;
}
.st-key-kpi_total [data-testid="stMetric"],
.st-key-kpi_completed [data-testid="stMetric"],
.st-key-kpi_pending [data-testid="stMetric"],
.st-key-kpi_overdue [data-testid="stMetric"],
.st-key-kpi_upcoming [data-testid="stMetric"] {
  background: transparent !important;
  border: none !important;
  padding: 0 !important;
  width: 100% !important;
}
.st-key-kpi_total [data-testid="stMetricDelta"],
.st-key-kpi_completed [data-testid="stMetricDelta"],
.st-key-kpi_pending [data-testid="stMetricDelta"],
.st-key-kpi_overdue [data-testid="stMetricDelta"],
.st-key-kpi_upcoming [data-testid="stMetricDelta"] {
  font-size: 0.74rem !important;
  white-space: nowrap !important;
}
.st-key-kpi_total { box-shadow: inset 0 4px 0 0 #3B82F6, 0 4px 16px rgba(55, 48, 163, 0.06) !important; }
.st-key-kpi_completed { box-shadow: inset 0 4px 0 0 #10B981, 0 4px 16px rgba(55, 48, 163, 0.06) !important; }
.st-key-kpi_pending { box-shadow: inset 0 4px 0 0 #F59E0B, 0 4px 16px rgba(55, 48, 163, 0.06) !important; }
.st-key-kpi_overdue { box-shadow: inset 0 4px 0 0 #EF4444, 0 4px 16px rgba(55, 48, 163, 0.06) !important; }
.st-key-kpi_upcoming { box-shadow: inset 0 4px 0 0 #6D4AFF, 0 4px 16px rgba(55, 48, 163, 0.06) !important; }
.st-key-card_ai_assistant {
  background: linear-gradient(180deg, #FFFFFF 0%, #F9FAFF 100%);
  border: 1px solid #DDD6FE;
  box-shadow: 0 8px 24px rgba(109, 74, 255, 0.08);
}
.st-key-card_productivity {
  background: #FFFFFF !important;
  border: 1px solid #E5E8F6 !important;
  border-radius: 16px !important;
  box-shadow: 0 4px 18px rgba(55, 48, 163, 0.05) !important;
}
.st-key-card_productivity h3,
.st-key-card_productivity [data-testid="stHeadingWithActionElements"] * {
  color: #1E1B4B !important;
}
.st-key-card_productivity p {
  color: #334155 !important;
}
.st-key-card_productivity [data-testid="stCaptionContainer"] p {
  color: #64748B !important;
}
/* Clean single-line card headings and compact segmented controls */
[data-testid="stMain"] [class*="st-key-card_"] h3 {
  font-size: 1.15rem !important;
  line-height: 1.3 !important;
}
[data-testid="stMain"] [class*="st-key-card_"] button p {
  font-size: 0.84rem !important;
  white-space: nowrap !important;
}
.st-key-card_overview [data-testid="stBaseButton-segmented_control"],
.st-key-card_overview [data-testid="stBaseButton-segmented_controlActive"] {
  padding: 0.25rem 0.55rem !important;
  font-size: 0.8rem !important;
}
/* High-contrast Light Theme Main Buttons */
[data-testid="stMain"] button[data-testid="stBaseButton-secondary"],
[data-testid="stMain"] button[data-testid="stPopoverButton"] {
  background-color: #FFFFFF !important;
  color: #1E1B4B !important;
  border: 1px solid #CBD5E1 !important;
}
[data-testid="stMain"] button[data-testid="stBaseButton-secondary"]:hover,
[data-testid="stMain"] button[data-testid="stPopoverButton"]:hover {
  background-color: #EEF2FF !important;
  color: #3730A3 !important;
  border-color: #6D4AFF !important;
}
[data-testid="stMain"] button[data-testid="stBaseButton-secondary"]:active,
[data-testid="stMain"] button[data-testid="stBaseButton-secondary"]:focus,
[data-testid="stMain"] button[data-testid="stPopoverButton"]:active,
[data-testid="stMain"] button[data-testid="stPopoverButton"]:focus {
  background-color: #E0E7FF !important;
  color: #1E1B4B !important;
  border-color: #3730A3 !important;
}
[data-testid="stMain"] button[data-testid="stBaseButton-primary"] {
  background-color: #6D4AFF !important;
  color: #FFFFFF !important;
  border: 1px solid #6D4AFF !important;
}
[data-testid="stMain"] button[data-testid="stBaseButton-primary"]:hover {
  background-color: #5B21B6 !important;
  color: #FFFFFF !important;
  border-color: #4F46E5 !important;
}
[data-testid="stMain"] button[data-testid="stBaseButton-primary"]:active,
[data-testid="stMain"] button[data-testid="stBaseButton-primary"]:focus {
  background-color: #4C1D95 !important;
  color: #FFFFFF !important;
}
/* Manage All Tasks CTA inside Productivity card */
.st-key-prod_manage_tasks button {
  background-color: #FFFFFF !important;
  color: #1E1B4B !important;
  border: 1px solid #CBD5E1 !important;
  font-weight: 600 !important;
}
.st-key-prod_manage_tasks button p,
.st-key-prod_manage_tasks button span,
.st-key-prod_manage_tasks button svg {
  color: #1E1B4B !important;
  fill: currentColor !important;
}
.st-key-prod_manage_tasks button:hover {
  background-color: #EEF2FF !important;
  color: #3730A3 !important;
  border-color: #6D4AFF !important;
}
.st-key-prod_manage_tasks button:hover p,
.st-key-prod_manage_tasks button:hover span,
.st-key-prod_manage_tasks button:hover svg {
  color: #3730A3 !important;
}
.st-key-prod_manage_tasks button:active,
.st-key-prod_manage_tasks button:focus {
  background-color: #E0E7FF !important;
  color: #1E1B4B !important;
  border-color: #3730A3 !important;
}
.st-key-prod_manage_tasks button:active p,
.st-key-prod_manage_tasks button:focus p,
.st-key-prod_manage_tasks button:active span,
.st-key-prod_manage_tasks button:focus span,
.st-key-prod_manage_tasks button:active svg,
.st-key-prod_manage_tasks button:focus svg {
  color: #1E1B4B !important;
}
/* Dark Indigo Sidebar Buttons */
[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"] {
  background: linear-gradient(90deg, #6D4AFF 0%, #4F46E5 100%) !important;
  color: #FFFFFF !important;
  border: 1px solid rgba(165, 180, 252, 0.35) !important;
}
[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"]:hover {
  background: linear-gradient(90deg, #7C3AED 0%, #6D4AFF 100%) !important;
  color: #FFFFFF !important;
}
[data-testid="stSidebar"] button[data-testid="stBaseButton-secondary"] {
  background-color: #232854 !important;
  color: #F8FAFC !important;
  border: 1px solid rgba(165, 180, 252, 0.35) !important;
}
[data-testid="stSidebar"] button[data-testid="stBaseButton-secondary"]:hover {
  background-color: #2E3469 !important;
  color: #FFFFFF !important;
  border-color: #818CF8 !important;
}
.tp-item-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.65rem;
  padding: 0.55rem 0;
  border-bottom: 1px solid #F1F5F9;
}
.tp-item-row:last-child { border-bottom: none; }
.tp-item-text { min-width: 0; flex: 1; }
.tp-item-title {
  font-weight: 600;
  font-size: 0.87rem;
  color: #1E1B4B;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.tp-item-meta { font-size: 0.75rem; color: #64748B; margin-top: 2px; }
</style>
""")
