import html
from datetime import datetime

import pandas as pd
import streamlit as st

from app.ui_helpers import (
    ASSETS_DIR,
    IST,
    PAGE_PATHS,
    api_request,
    build_overview_timeseries,
    compute_task_metrics,
    fetch_list,
    fetch_tasks,
    format_ist_relative,
    get_api_data,
    get_cached_status,
    get_token_digest,
    parse_ist,
    refresh_data,
    run_chat_turn,
    status_pill_html,
)

now = datetime.now(IST)
token_digest = get_token_digest()
health_ok, _ = get_api_data("/health", token_digest)
tasks, _ = fetch_tasks()
reminders, _ = fetch_list("/api/reminders", "reminders")
activity_items, _ = fetch_list("/api/activity?limit=6", "activity")
status_ok, status_data = get_cached_status(token_digest)
services = status_data.get("services", {}) if status_ok else {}
metrics = compute_task_metrics(tasks, now)

# Welcome Header + IST Date/Time Pill
welcome_col, date_col = st.columns([3.4, 1.3], vertical_alignment="center")
with welcome_col:
    user_name = st.session_state.get("user_display_name", "NAGA POOJITH")
    st.header(f"Welcome back, {user_name}!")
    st.markdown("**TASKPULSE** · **AI-Powered Task & Reminder Automation** · Stay on track. Never miss a moment.")

with date_col:
    with st.container(key="date_pill", border=True):
        st.markdown(f":material/calendar_today: **{now.strftime('%A, %b %d, %Y')}**")
        st.caption(f"{now.strftime('%I:%M %p')} · IST (Asia/Kolkata)")

st.space("small")

# Full-Width 5 KPI Cards Row (plenty of width, zero cramped truncation)
total = metrics["total"]
comp_delta = f"{metrics['completion_rate']}%" if metrics["completion_rate"] > 0 else 0
kpi_specs = [
    ("kpi_total", ":material/assignment: Total Tasks", total, metrics["series"]["total"][-1], "new in 24h", "normal", metrics["series"]["total"]),
    ("kpi_completed", ":material/check_circle: Completed", metrics["completed"], comp_delta, "completed", "normal", metrics["series"]["completed"]),
    ("kpi_pending", ":material/pending_actions: Pending", metrics["pending"], metrics["in_progress"], "in progress", "off", metrics["series"]["pending"]),
    ("kpi_overdue", ":material/warning: Overdue", metrics["overdue"], metrics["overdue"], "due now" if metrics["overdue"] else "on track", "inverse", metrics["series"]["overdue"]),
    ("kpi_upcoming", ":material/event_upcoming: Upcoming", metrics["upcoming"], metrics["high"], "high priority", "off", metrics["series"]["upcoming"]),
]
kpi_cols = st.columns(5, gap="medium")
for col, (key, label, value, delta, desc, delta_color, spark) in zip(kpi_cols, kpi_specs):
    with col:
        with st.container(key=key, border=True, height="stretch"):
            st.metric(
                label=label,
                value=value,
                delta=delta,
                delta_description=desc,
                delta_color=delta_color,
                chart_data=spark,
                chart_type="area",
                border=False,
                height="stretch",
            )

st.space("small")

# Balanced Main Split: Left Analytics & Operations | Right Embedded AI Assistant
main_col, ai_col = st.columns([2.1, 1.05], gap="medium", vertical_alignment="top")

with main_col:
    # Analytics Row
    chart_left, chart_right = st.columns([1.22, 1.0], gap="medium")

    with chart_left:
        with st.container(key="card_overview", border=True, height="stretch"):
            st.subheader("Task Overview", icon=":material/show_chart:")
            selected_range = st.segmented_control(
                "Time window",
                ["7D", "30D", "90D"],
                key="overview_range",
                label_visibility="collapsed",
            ) or "7D"

            view_mode = st.segmented_control(
                "Analytics view",
                ["Weekly Completion", "Priority Breakdown"],
                default="Weekly Completion",
                key="overview_analytics_view",
                label_visibility="collapsed",
            ) or "Weekly Completion"

            if view_mode == "Weekly Completion":
                days_map = {"7D": 7, "30D": 30, "90D": 90}
                ts_df = build_overview_timeseries(tasks, days_map.get(selected_range, 7), now)
                st.echarts_chart(
                    {
                        "tooltip": {"trigger": "axis"},
                        "legend": {"top": 0, "right": 0, "textStyle": {"color": "#334155"}},
                        "grid": {"left": "9%", "right": "4%", "top": 36, "bottom": 28},
                        "dataset": {"source": ts_df},
                        "xAxis": {
                            "type": "category",
                            "boundaryGap": False,
                            "axisLabel": {"color": "#64748B"},
                        },
                        "yAxis": {
                            "type": "value",
                            "minInterval": 1,
                            "axisLabel": {"color": "#64748B"},
                            "splitLine": {"lineStyle": {"color": "#E2E8F0"}},
                        },
                        "series": [
                            {
                                "type": "line",
                                "name": "Scheduled",
                                "smooth": True,
                                "itemStyle": {"color": "#3B82F6"},
                                "areaStyle": {"opacity": 0.18, "color": "#3B82F6"},
                                "encode": {"x": "Date", "y": "Scheduled"},
                            },
                            {
                                "type": "line",
                                "name": "Completed",
                                "smooth": True,
                                "itemStyle": {"color": "#6D4AFF"},
                                "areaStyle": {"opacity": 0.18, "color": "#6D4AFF"},
                                "encode": {"x": "Date", "y": "Completed"},
                            },
                        ],
                    },
                    height=205,
                    key="overview_line_chart",
                    alt="Scheduled and completed task trend from Supabase records",
                )
            else:
                prio_df = pd.DataFrame({
                    "Priority": ["High", "Medium", "Low"],
                    "Tasks": [metrics["high"], metrics["medium"], metrics["low"]],
                })
                st.echarts_chart(
                    {
                        "tooltip": {"trigger": "axis"},
                        "grid": {"left": "10%", "right": "6%", "top": 24, "bottom": 28},
                        "dataset": {"source": prio_df},
                        "xAxis": {"type": "category", "axisLabel": {"color": "#64748B"}},
                        "yAxis": {
                            "type": "value",
                            "minInterval": 1,
                            "axisLabel": {"color": "#64748B"},
                            "splitLine": {"lineStyle": {"color": "#E2E8F0"}},
                        },
                        "series": [
                            {
                                "type": "bar",
                                "barWidth": "42%",
                                "colorBy": "data",
                                "itemStyle": {"borderRadius": [8, 8, 0, 0]},
                                "encode": {"x": "Priority", "y": "Tasks"},
                            }
                        ],
                        "color": ["#EF4444", "#F59E0B", "#3B82F6"],
                    },
                    height=205,
                    key="priority_bar_chart",
                    alt="Task count grouped by high, medium, and low priority",
                )

    with chart_right:
        with st.container(key="card_distribution", border=True, height="stretch"):
            st.subheader("Task Distribution", icon=":material/donut_large:")
            dist_df = pd.DataFrame({
                "Status": ["Pending", "In Progress", "Completed"],
                "Count": [metrics["pending"], metrics["in_progress"], metrics["completed"]],
            })
            if total == 0:
                st.info("No tasks in Supabase yet. Create your first task to populate charts.")
            else:
                st.echarts_chart(
                    {
                        "tooltip": {"trigger": "item", "formatter": "{b}: {c} ({d}%)"},
                        "legend": {"bottom": 0, "textStyle": {"color": "#334155"}},
                        "color": ["#3B82F6", "#6D4AFF", "#10B981"],
                        "dataset": {"source": dist_df},
                        "title": {
                            "text": str(total),
                            "subtext": "Total",
                            "left": "center",
                            "top": "36%",
                            "textStyle": {"fontSize": 22, "fontWeight": 700, "color": "#1E1B4B"},
                            "subtextStyle": {"fontSize": 12, "color": "#64748B"},
                        },
                        "series": [
                            {
                                "type": "pie",
                                "radius": ["54%", "76%"],
                                "center": ["50%", "44%"],
                                "avoidLabelOverlap": True,
                                "label": {"show": False},
                                "encode": {"itemName": "Status", "value": "Count"},
                            }
                        ],
                    },
                    height=245,
                    key="distribution_donut_chart",
                    alt="Donut chart showing task distribution across pending, in progress, and completed",
                )
                st.caption(
                    f"Pending: {metrics['pending']} · In Progress: {metrics['in_progress']} · Completed: {metrics['completed']}"
                )

    st.space("small")

    # Operations Row 1: Upcoming Tasks | Upcoming Reminders
    up_col, rem_col = st.columns(2, gap="medium")

    with up_col:
        with st.container(key="card_upcoming_tasks", border=True, height="stretch"):
            t_hdr, t_btn = st.columns([1.8, 1.2], vertical_alignment="center")
            t_hdr.subheader("Upcoming Tasks", icon=":material/task_alt:")
            if t_btn.button("View All", key="dash_view_tasks", width="stretch"):
                st.switch_page(PAGE_PATHS["Tasks"])

            active_tasks = []
            for t in tasks:
                if t.get("status") != "completed":
                    due_dt = parse_ist(t.get("due_at"))
                    active_tasks.append((due_dt or now, t))
            active_tasks.sort(key=lambda pair: pair[0])

            if not active_tasks:
                st.caption("No pending or upcoming tasks.")
            else:
                for due_dt, t in active_tasks[:4]:
                    tid = t.get("id")
                    prio = str(t.get("priority") or "medium").lower()
                    tone = "red" if prio == "high" else "orange" if prio == "medium" else "blue"
                    is_late = due_dt < now
                    row_l, row_r = st.columns([4.5, 1], vertical_alignment="center")
                    with row_l:
                        due_text = format_ist_relative(t.get("due_at"), now)
                        late_pill = status_pill_html("Overdue", "red") if is_late else status_pill_html(prio.title(), tone)
                        st.html(
                            f'<div class="tp-item-row" style="border:none;padding:3px 0;">'
                            f'<div class="tp-item-text"><div class="tp-item-title">{html.escape(str(t.get("title", "Untitled")))}</div>'
                            f'<div class="tp-item-meta">{html.escape(due_text)}</div></div>'
                            f'{late_pill}</div>'
                        )
                    with row_r:
                        if tid and st.button("", key=f"dash_done_{tid}", icon=":material/check:", help="Mark completed", width="stretch"):
                            ok, res = api_request("PATCH", f"/tasks/{tid}/complete")
                            if ok:
                                st.toast("Task completed.", icon=":material/check_circle:")
                                refresh_data()
                                st.rerun()
                            else:
                                st.error(str(res))

    with rem_col:
        with st.container(key="card_upcoming_reminders", border=True, height="stretch"):
            r_hdr, r_btn = st.columns([1.75, 1.35], vertical_alignment="center")
            r_hdr.subheader("Scheduled Reminders", icon=":material/notifications_active:")
            if r_btn.button("Email Logs", key="dash_view_email_rem", width="stretch"):
                st.switch_page(PAGE_PATHS["Email Activity"])

            pending_rems = [r for r in reminders if r.get("sent_status") == "pending"]
            display_rems = pending_rems[:4] if pending_rems else reminders[:4]
            if not display_rems:
                st.caption("No reminders scheduled yet.")
            else:
                for r in display_rems:
                    r_status = str(r.get("sent_status") or "pending").lower()
                    tone = "green" if r_status == "sent" else "red" if r_status == "failed" else "orange" if r_status == "pending" else "gray"
                    title = html.escape(str(r.get("task_title") or "Task reminder"))
                    when = html.escape(format_ist_relative(r.get("reminder_time"), now))
                    st.html(
                        f'<div class="tp-item-row">'
                        f'<div class="tp-item-text"><div class="tp-item-title">{title}</div>'
                        f'<div class="tp-item-meta">{when}</div></div>'
                        f'{status_pill_html(r_status.title(), tone)}</div>'
                    )

    st.space("small")

    # Operations Row 2: Calendar Sync | Recent Activity
    cal_col, act_col = st.columns(2, gap="medium")

    with cal_col:
        with st.container(key="card_calendar_sync", border=True, height="stretch"):
            c_hdr, c_btn = st.columns([1.22, 1.48], vertical_alignment="center")
            c_hdr.subheader("Calendar Sync", icon=":material/event:")
            if c_btn.button("Open Calendar", key="dash_open_cal", width="stretch"):
                st.switch_page(PAGE_PATHS["Calendar"])

            cal_state = services.get("calendar", {"status": "Unknown", "message": "Status not checked yet."})
            cal_status = cal_state.get("status", "Unknown")
            cal_tone = "green" if cal_status == "Connected" else "red" if cal_status == "Disconnected" else "orange"
            st.html(status_pill_html(cal_status, cal_tone))
            if cal_state.get("checked_at"):
                st.caption(f"Last check: {format_ist_relative(cal_state['checked_at'], now)}")

            events_list, events_err = fetch_list("/api/calendar-events", "events")
            if events_err:
                st.caption("Upcoming events unavailable.")
            else:
                st.markdown(f"**{len(events_list)}** upcoming event(s)")
                for ev in events_list[:2]:
                    ev_title = html.escape(str(ev.get("title") or "Calendar event"))
                    ev_when = html.escape(format_ist_relative(ev.get("start"), now))
                    st.html(
                        f'<div class="tp-item-row">'
                        f'<div class="tp-item-text"><div class="tp-item-title">{ev_title}</div>'
                        f'<div class="tp-item-meta">{ev_when}</div></div></div>'
                    )

    with act_col:
        with st.container(key="card_recent_activity", border=True, height="stretch"):
            a_hdr, a_btn = st.columns([1.6, 1.25], vertical_alignment="center")
            a_hdr.subheader("Recent Activity", icon=":material/history:")
            if a_btn.button("View Emails", key="dash_view_emails", width="stretch"):
                st.switch_page(PAGE_PATHS["Email Activity"])

            if not activity_items:
                st.caption("No recent activity recorded yet.")
            else:
                for item in activity_items[:4]:
                    action = str(item.get("action", "activity")).replace("_", " ").title()
                    details = item.get("details") or {}
                    title = details.get("title") or details.get("event_title") or "TASKPULSE event"
                    when = format_ist_relative(item.get("created_at"), now)
                    st.html(
                        f'<div class="tp-item-row">'
                        f'<div class="tp-item-text"><div class="tp-item-title">{html.escape(action)}: {html.escape(str(title))}</div>'
                        f'<div class="tp-item-meta">{html.escape(when)}</div></div></div>'
                    )

# Right Column: Embedded AI Assistant Panel + Productivity Overview Card
with ai_col:
    with st.container(key="card_ai_assistant", border=True):
        ai_hdr, ai_badge = st.columns([2.1, 1], vertical_alignment="center")
        ai_hdr.subheader("AI Assistant", icon=":material/auto_awesome:")
        ai_online = health_ok and services.get("gemini", {}).get("status") == "Connected" and services.get("mcp", {}).get("status") == "Connected"
        with ai_badge:
            if ai_online:
                st.badge("Online", color="green")
            elif health_ok:
                st.badge("Checking", color="orange")
            else:
                st.badge("Offline", color="red")
        st.caption("Gemini + MCP Tools, Resources & Prompts")

        st.image(str(ASSETS_DIR / "ai_bot.svg"), width=84, alt="TASKPULSE AI assistant avatar")

        if not st.session_state.messages:
            with st.chat_message("assistant", avatar=":material/smart_toy:"):
                st.write("Hello! I'm TASKPULSE AI. How can I help you stay on track today?")
        else:
            for msg in st.session_state.messages[-4:]:
                avatar = ":material/smart_toy:" if msg["role"] == "assistant" else ":material/person:"
                with st.chat_message(msg["role"], avatar=avatar):
                    st.write(msg["content"])

        quick_prompts = [
            ("Create a high-priority task", "Help me create a high-priority task"),
            ("Show my upcoming events", "Show my upcoming events"),
            ("Check overdue tasks", "Show my overdue tasks"),
        ]
        clicked_prompt = None
        for label, prompt_text in quick_prompts:
            if st.button(label, key=f"quick_ai_{label}", width="stretch", icon=":material/auto_awesome:"):
                clicked_prompt = prompt_text

        chat_prompt = st.chat_input(
            "Ask me anything...",
            key="overview_chat_input",
            submit_mode="disable",
        )
        effective_prompt = chat_prompt or clicked_prompt
        if effective_prompt:
            with st.status(":shimmer[Working with Gemini and MCP...]", type="compact") as status:
                ok, result_text, meta = run_chat_turn(effective_prompt)
                tools = meta.get("tools_used", [])
                status.update(
                    label=f"Completed ({len(tools)} MCP call(s))" if ok else "Assistant error",
                    state="complete" if ok else "error",
                )
            if not ok:
                st.error(result_text)
            else:
                st.rerun()

        if st.button("Open Full AI Workspace", key="open_full_ai", width="stretch", icon=":material/open_in_full:"):
            st.switch_page(PAGE_PATHS["AI Assistant"])

    st.space("small")

    with st.container(key="card_productivity", border=True):
        st.subheader("Productivity Overview", icon=":material/trending_up:")
        st.write(
            f"**{metrics['completion_rate']}%** completion rate across **{metrics['total']}** tracked tasks."
        )
        st.caption(
            f"{metrics['upcoming']} upcoming · {metrics['overdue']} overdue · IST timezone synced"
        )
        if st.button("Manage All Tasks", key="prod_manage_tasks", width="stretch", icon=":material/arrow_forward:"):
            st.switch_page(PAGE_PATHS["Tasks"])

st.space("small")

# Full-Width System Status Bar (clean 7-tile layout)
with st.container(key="card_system_status", border=True):
    s_hdr, s_badge, s_btn = st.columns([2.5, 1.5, 0.9], vertical_alignment="center")
    s_hdr.subheader("System Status", icon=":material/monitor_heart:")

    service_items = [
        ("FastAPI", {"status": "Connected" if health_ok else "Disconnected"}),
        ("Supabase", services.get("database", {"status": "Unknown"})),
        ("Gemini AI", services.get("gemini", {"status": "Unknown"})),
        ("MCP Server", services.get("mcp", {"status": "Unknown"})),
        ("Gmail", services.get("gmail", {"status": "Unknown"})),
        ("Calendar", services.get("calendar", {"status": "Unknown"})),
        ("Reminder Worker", services.get("reminder_worker", {"status": "Unknown"})),
    ]
    all_ok = all(item[1].get("status") == "Connected" for item in service_items)
    with s_badge:
        if all_ok:
            st.badge("All Systems Operational", color="green", icon=":material/check_circle:")
        else:
            st.badge("Needs Attention", color="orange", icon=":material/info:")
    with s_btn:
        if st.button("Re-check", key="dash_recheck_status", width="stretch"):
            get_cached_status.clear()
            st.rerun()

    with st.grid("auto", min_column_width=140, gap="small"):
        for svc_name, svc_state in service_items:
            st_label = svc_state.get("status", "Unknown")
            tone = "green" if st_label == "Connected" else "red" if st_label == "Disconnected" else "orange"
            with st.container(border=True):
                st.caption(f"**{svc_name}**")
                st.html(status_pill_html(st_label, tone))
