from datetime import datetime, time, timedelta

import streamlit as st

from app.ui_helpers import (
    IST,
    api_request,
    fetch_list,
    format_ist,
    get_cached_status,
    get_token_digest,
    parse_ist,
    refresh_data,
)

st.title("Calendar", icon=":material/calendar_month:")
st.caption("Google Calendar synchronization status and upcoming schedule events in IST (Asia/Kolkata).")

now = datetime.now(IST)
status_ok, status_data = get_cached_status(get_token_digest())
cal_service_status = (status_data.get("services", {}).get("calendar") or {}) if status_ok else {}

top_l, top_r = st.columns([3.5, 1], vertical_alignment="center", gap="medium")
with top_l:
    st_label = cal_service_status.get("status", "Unknown")
    msg = cal_service_status.get("message", "Click Refresh to verify Google Calendar connection.")
    if st_label == "Connected":
        st.success(msg, title="Google Calendar Connected", icon=":material/check_circle:")
    elif st_label == "Disconnected":
        st.error(msg, title="Google Calendar Disconnected", icon=":material/error:")
    else:
        st.info(msg, title=f"Calendar Status: {st_label}", icon=":material/info:")
with top_r:
    if st.button("Refresh calendar", width="stretch", icon=":material/refresh:"):
        refresh_data()
        st.rerun()

with st.expander("Create standalone calendar event", expanded=False, icon=":material/event_available:"):
    with st.form("create_cal_event_form"):
        ev_title = st.text_input("Event title", placeholder="e.g. Project review meeting")
        ev_desc = st.text_area("Description")
        c1, c2, c3 = st.columns(3)
        ev_date = c1.date_input("Date (IST)", value=now.date())
        ev_start = c2.time_input("Start time (IST)", value=time(10, 0))
        ev_end = c3.time_input("End time (IST)", value=time(11, 0))
        submit_ev = st.form_submit_button("Create event", type="primary", width="stretch")

    if submit_ev:
        if not ev_title.strip():
            st.error("Event title is required.")
        else:
            start_iso = datetime.combine(ev_date, ev_start).replace(tzinfo=IST).isoformat()
            end_iso = datetime.combine(ev_date, ev_end).replace(tzinfo=IST).isoformat()
            ok, res = api_request(
                "POST",
                "/api/calendar-events",
                json={
                    "title": ev_title.strip(),
                    "description": ev_desc.strip(),
                    "start_time": start_iso,
                    "end_time": end_iso,
                },
                timeout=20,
            )
            if ok:
                st.toast("Calendar event created.", icon=":material/check_circle:")
                refresh_data()
                st.rerun()
            else:
                st.error(str(res))

events, error = fetch_list("/api/calendar-events", "events")
if error:
    st.error(f"Google Calendar could not be loaded: {error}")
elif not events:
    st.info("No upcoming Google Calendar events found.")
else:
    st.caption(f"Showing {len(events)} upcoming event(s)")
    for event in events:
        event_id = event.get("event_id")
        with st.container(border=True):
            h_l, h_r = st.columns([3.8, 1.4], vertical_alignment="center")
            h_l.subheader(event.get("title") or "Untitled event")
            linked_status = event.get("event_status", "external")
            with h_r:
                with st.container(horizontal=True, horizontal_alignment="right"):
                    if linked_status == "created":
                        st.badge("Task Synced", color="green", icon=":material/link:")
                    else:
                        st.badge("Calendar Event", color="blue", icon=":material/event:")

            if event.get("task_title"):
                st.caption(f":material/task_alt: Linked task: **{event['task_title']}**")
            st.write(f"**Start:** {format_ist(event.get('start'))}  |  **End:** {format_ist(event.get('end'))}")
            if event.get("description"):
                st.caption(event["description"])

            with st.container(horizontal=True):
                if event.get("event_link"):
                    st.link_button("Open in Google Calendar", event["event_link"], icon=":material/open_in_new:")
                with st.popover("Manage event", icon=":material/edit:"):
                    start_dt = parse_ist(event.get("start")) or now
                    end_dt = parse_ist(event.get("end")) or (start_dt + timedelta(hours=1))
                    with st.form(f"edit_cal_{event_id}"):
                        u_title = st.text_input("Title", value=event.get("title", ""))
                        u_desc = st.text_area("Description", value=event.get("description", ""))
                        u_date = st.date_input("Date (IST)", value=start_dt.date())
                        u_start = st.time_input("Start time (IST)", value=start_dt.time().replace(tzinfo=None))
                        u_end = st.time_input("End time (IST)", value=end_dt.time().replace(tzinfo=None))
                        save_ev = st.form_submit_button("Save event changes", width="stretch", type="primary")
                    if save_ev:
                        ok, res = api_request(
                            "PUT",
                            f"/api/calendar-events/{event_id}",
                            json={
                                "title": u_title.strip(),
                                "description": u_desc.strip(),
                                "start_time": datetime.combine(u_date, u_start).replace(tzinfo=IST).isoformat(),
                                "end_time": datetime.combine(u_date, u_end).replace(tzinfo=IST).isoformat(),
                            },
                            timeout=20,
                        )
                        if ok:
                            st.toast("Calendar event updated.", icon=":material/check_circle:")
                            refresh_data()
                            st.rerun()
                        else:
                            st.error(str(res))

                    confirm_del = st.checkbox("Confirm delete event", key=f"cal_del_confirm_{event_id}")
                    if st.button("Delete event", key=f"cal_del_btn_{event_id}", disabled=not confirm_del, type="primary"):
                        ok, res = api_request("DELETE", f"/api/calendar-events/{event_id}", timeout=20)
                        if ok:
                            st.toast("Event deleted.", icon=":material/delete:")
                            refresh_data()
                            st.rerun()
                        else:
                            st.error(str(res))
