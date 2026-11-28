import streamlit as st

from app.ui_helpers import api_request, fetch_list, format_ist, get_cached_status, get_token_digest, refresh_data

st.title("Email Activity", icon=":material/mail:")
st.caption("Gmail notification delivery history, scheduled reminder queue, and recent mailbox status.")

status_ok, status_data = get_cached_status(get_token_digest())
gmail_state = (status_data.get("services", {}).get("gmail") or {}) if status_ok else {}
worker_state = (status_data.get("services", {}).get("reminder_worker") or {}) if status_ok else {}

c_g, c_w = st.columns(2, gap="medium")
with c_g:
    if gmail_state.get("status") == "Connected":
        st.success(gmail_state.get("message", "Gmail API connected."), title="Gmail Integration Connected", icon=":material/check_circle:")
    else:
        st.warning(
            gmail_state.get("message", "Gmail status could not be verified."),
            title=f"Gmail Status: {gmail_state.get('status', 'Unknown')}",
            icon=":material/warning:",
        )
with c_w:
    w_status = worker_state.get("status", "Unknown")
    if w_status == "Connected":
        st.success(worker_state.get("message", "Worker active."), title="Reminder Worker Running", icon=":material/check_circle:")
    else:
        st.info(
            f"{worker_state.get('message', 'Worker heartbeat not detected.')} Start `python -m services.reminder_service` for background delivery.",
            title=f"Reminder Worker: {w_status}",
            icon=":material/notifications_active:",
        )

reminders, rem_err = fetch_list("/api/reminders", "reminders")
activity, act_err = fetch_list("/api/activity?limit=100", "activity")

if rem_err or act_err:
    st.error(f"Could not load email activity: {rem_err or act_err}")
else:
    email_events = [item for item in activity if item.get("action") in ("email_sent", "email_failed")]
    sent_count = sum(1 for r in reminders if r.get("sent_status") == "sent")
    failed_count = sum(1 for r in reminders if r.get("sent_status") == "failed")
    pending_count = sum(1 for r in reminders if r.get("sent_status") == "pending")

    m1, m2, m3 = st.columns(3, gap="medium")
    m1.metric("Emails Sent", sent_count, border=True, height="stretch")
    m2.metric("Delivery Failures", failed_count, border=True, height="stretch")
    m3.metric("Queued Reminders", pending_count, border=True, height="stretch")

    st.space("small")

    view_choice = st.segmented_control(
        "Email Activity View",
        ["Delivery Logs", "Scheduled Queue", "Recent Gmail Messages"],
        default="Delivery Logs",
    ) or "Delivery Logs"

    if view_choice == "Delivery Logs":
        if not email_events:
            st.info("No automated email delivery attempts logged yet.")
        for item in email_events:
            details = item.get("details") or {}
            is_sent = item.get("action") == "email_sent"
            with st.container(border=True):
                l_col, r_col = st.columns([4, 1], vertical_alignment="center")
                l_col.write(f"**{details.get('title') or 'Task Reminder'}**")
                with r_col:
                    with st.container(horizontal=True, horizontal_alignment="right"):
                        st.badge("Sent" if is_sent else "Failed", color="green" if is_sent else "red")
                st.caption(f"Recorded: {format_ist(item.get('created_at'))}")
                if details.get("error"):
                    st.error(str(details["error"]))
    elif view_choice == "Scheduled Queue":
        if not reminders:
            st.info("No reminders currently stored in Supabase.")
        for rem in reminders:
            rid = rem.get("id")
            st_val = str(rem.get("sent_status") or "pending")
            color = "orange" if st_val == "pending" else "green" if st_val == "sent" else "red" if st_val == "failed" else "gray"
            with st.container(border=True):
                rl, rr = st.columns([4, 1.2], vertical_alignment="center")
                rl.write(f"**{rem.get('task_title') or 'Task Reminder'}**")
                with rr:
                    with st.container(horizontal=True, horizontal_alignment="right"):
                        st.badge(st_val.title(), color=color)
                st.caption(f"Scheduled: {format_ist(rem.get('reminder_time'))} · Delivered: {format_ist(rem.get('sent_at'))}")
                if st_val == "pending" and rid:
                    if st.button("Cancel scheduled reminder", key=f"email_cancel_rem_{rid}", icon=":material/cancel:"):
                        ok, res = api_request("PATCH", f"/api/reminders/{rid}/cancel")
                        if ok:
                            st.toast("Reminder cancelled.", icon=":material/check_circle:")
                            refresh_data()
                            st.rerun()
                        else:
                            st.error(str(res))
    else:
        emails, mail_err = fetch_list("/api/emails?max_results=10", "emails")
        if mail_err:
            st.warning(f"Could not fetch recent Gmail messages: {mail_err}")
        elif not emails:
            st.info("No recent Gmail messages returned.")
        else:
            for mail in emails:
                with st.container(border=True):
                    st.write(f"**{mail.get('subject', 'No subject')}**")
                    st.caption(f"From: {mail.get('sender', 'Unknown')} · Date: {mail.get('date', 'Unknown')}")
