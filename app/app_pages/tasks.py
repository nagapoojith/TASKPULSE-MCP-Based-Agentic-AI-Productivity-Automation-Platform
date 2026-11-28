from datetime import datetime, time

import streamlit as st

from app.ui_helpers import (
    IST,
    api_request,
    compute_task_metrics,
    fetch_tasks,
    format_ist,
    parse_ist,
    refresh_data,
)

st.title("Tasks", icon=":material/checklist:")
st.caption("Manage all tasks in Supabase. Every create, update, completion, and deletion keeps Google Calendar and reminders synchronized.")

tasks, task_error = fetch_tasks()
now = datetime.now(IST)
metrics = compute_task_metrics(tasks, now)

if task_error:
    st.error(f"Could not load tasks: {task_error}")

m1, m2, m3, m4 = st.columns(4, gap="medium")
m1.metric("Total", metrics["total"], border=True, height="stretch")
m2.metric("Pending", metrics["pending"], border=True, height="stretch")
m3.metric("Completed", metrics["completed"], border=True, height="stretch")
m4.metric("Overdue", metrics["overdue"], border=True, height="stretch")

st.space("small")

with st.expander("Create a new task", expanded=False, icon=":material/add_task:"):
    with st.form("create_task_form"):
        col_a, col_b = st.columns([2.2, 1])
        title = col_a.text_input("Task title", placeholder="e.g. Complete AI project presentation")
        priority = col_b.selectbox("Priority", ["low", "medium", "high"], index=1)
        description = st.text_area("Description", placeholder="Optional notes or details")
        col_d, col_t = st.columns(2)
        due_date = col_d.date_input("Due date (IST)", value=now.date())
        due_time = col_t.time_input("Due time (IST)", value=time(18, 0))
        submitted = st.form_submit_button("Create task & sync integrations", type="primary", width="stretch", icon=":material/add:")

    if submitted:
        if not title.strip():
            st.error("Task title is required.")
        else:
            due_at = datetime.combine(due_date, due_time).replace(tzinfo=IST).isoformat()
            ok, result = api_request(
                "POST",
                "/tasks",
                json={
                    "title": title.strip(),
                    "description": description.strip(),
                    "due_at": due_at,
                    "priority": priority,
                },
                timeout=25,
            )
            if ok and result.get("success"):
                st.toast(result.get("message", "Task created!"), icon=":material/check_circle:")
                refresh_data()
                st.rerun()
            else:
                refresh_data()
                st.error(f"Task action returned an integration warning or error: {result}")

st.session_state.setdefault("tasks_search", st.session_state.get("dashboard_search", ""))
search_value = st.text_input(
    "Search tasks",
    key="tasks_search",
    placeholder="Filter by title or description...",
)

f1, f2, f3 = st.columns([1.4, 1.2, 1.0], vertical_alignment="bottom", gap="medium")
status_filter = f1.segmented_control(
    "Status",
    ["all", "pending", "in_progress", "completed"],
    default="all",
    format_func=lambda s: s.replace("_", " ").title(),
) or "all"
priority_filter = f2.segmented_control(
    "Priority",
    ["all", "high", "medium", "low"],
    default="all",
    format_func=lambda p: p.title(),
) or "all"
sort_option = f3.selectbox("Sort by", ["Due date", "Priority", "Created date", "Title"])

filtered = list(tasks)
if status_filter != "all":
    filtered = [t for t in filtered if t.get("status") == status_filter]
if priority_filter != "all":
    filtered = [t for t in filtered if t.get("priority") == priority_filter]
if search_value:
    needle = search_value.strip().lower()
    filtered = [
        t for t in filtered
        if needle in str(t.get("title", "")).lower() or needle in str(t.get("description", "")).lower()
    ]

if sort_option == "Due date":
    filtered.sort(key=lambda t: str(t.get("due_at") or ""))
elif sort_option == "Priority":
    rank = {"high": 0, "medium": 1, "low": 2}
    filtered.sort(key=lambda t: rank.get(str(t.get("priority")), 3))
elif sort_option == "Created date":
    filtered.sort(key=lambda t: str(t.get("created_at") or ""), reverse=True)
else:
    filtered.sort(key=lambda t: str(t.get("title", "")).lower())

st.caption(f"Showing {len(filtered)} of {len(tasks)} tasks")

if not filtered:
    st.info("No tasks match the current filters.", icon=":material/search_off:")

for task in filtered:
    task_id = task.get("id")
    due = parse_ist(task.get("due_at"))
    status_val = str(task.get("status") or "pending")
    prio_val = str(task.get("priority") or "medium")
    is_overdue = bool(due and due < now and status_val != "completed")

    with st.container(border=True):
        top_l, top_r = st.columns([3.8, 1.6], vertical_alignment="center")
        top_l.subheader(task.get("title", "Untitled task"))
        with top_r:
            with st.container(horizontal=True, horizontal_alignment="right"):
                prio_color = "red" if prio_val == "high" else "orange" if prio_val == "medium" else "blue"
                st.badge(prio_val.title(), color=prio_color)
                if is_overdue:
                    st.badge("Overdue", color="red")
                elif status_val == "completed":
                    st.badge("Completed", color="green")
                elif status_val == "in_progress":
                    st.badge("In Progress", color="violet")
                else:
                    st.badge("Pending", color="orange")

        st.write(task.get("description") or "No description provided.")
        d1, d2 = st.columns(2)
        d1.caption(f":material/event: **Due:** {format_ist(task.get('due_at'))}")
        d2.caption(f":material/schedule: **Created:** {format_ist(task.get('created_at'))}")

        if task_id:
            with st.container(horizontal=True):
                if status_val != "completed":
                    if st.button("Complete", key=f"complete_{task_id}", type="primary", icon=":material/check_circle:"):
                        ok, res = api_request("PATCH", f"/tasks/{task_id}/complete")
                        if ok:
                            st.toast(res.get("message", "Task completed."), icon=":material/check_circle:")
                            refresh_data()
                            st.rerun()
                        else:
                            st.error(str(res))

                with st.popover("Edit", icon=":material/edit:"):
                    edit_title = st.text_input("Title", value=task.get("title", ""), key=f"edit_title_{task_id}")
                    edit_desc = st.text_area("Description", value=task.get("description") or "", key=f"edit_desc_{task_id}")
                    c_p, c_s = st.columns(2)
                    edit_priority = c_p.selectbox(
                        "Priority",
                        ["low", "medium", "high"],
                        index=["low", "medium", "high"].index(prio_val if prio_val in ("low", "medium", "high") else "medium"),
                        key=f"edit_prio_{task_id}",
                    )
                    edit_status = c_s.selectbox(
                        "Status",
                        ["pending", "in_progress", "completed"],
                        index=["pending", "in_progress", "completed"].index(status_val if status_val in ("pending", "in_progress", "completed") else "pending"),
                        key=f"edit_status_{task_id}",
                    )
                    current_due = due or now
                    c_d, c_t = st.columns(2)
                    edit_date = c_d.date_input("Due date", value=current_due.date(), key=f"edit_date_{task_id}")
                    edit_time = c_t.time_input("Due time (IST)", value=current_due.time().replace(tzinfo=None), key=f"edit_time_{task_id}")
                    if st.button("Save changes", key=f"save_task_{task_id}", type="primary", width="stretch"):
                        if not edit_title.strip():
                            st.error("Title is required.")
                        else:
                            payload = {
                                "title": edit_title.strip(),
                                "description": edit_desc.strip(),
                                "priority": edit_priority,
                                "status": edit_status,
                                "due_at": datetime.combine(edit_date, edit_time).replace(tzinfo=IST).isoformat(),
                            }
                            ok, res = api_request("PUT", f"/tasks/{task_id}", json=payload, timeout=25)
                            if ok:
                                st.toast("Task and linked integrations updated.", icon=":material/check_circle:")
                                refresh_data()
                                st.rerun()
                            else:
                                st.error(str(res))

                with st.popover("Delete", icon=":material/delete:"):
                    st.warning("This deletes the task, its linked Google Calendar event, and its reminders.")
                    confirm = st.checkbox("Confirm permanent deletion", key=f"confirm_del_{task_id}")
                    if st.button("Delete permanently", key=f"del_task_{task_id}", disabled=not confirm, type="primary"):
                        ok, res = api_request("DELETE", f"/tasks/{task_id}", timeout=25)
                        if ok:
                            st.toast("Task deleted.", icon=":material/delete:")
                            refresh_data()
                            st.rerun()
                        else:
                            st.error(str(res))
