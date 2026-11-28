from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from services import email_templates, reminder_service

IST = ZoneInfo("Asia/Kolkata")


def test_render_all_four_email_types_branding_and_details(monkeypatch):
    monkeypatch.setenv("TASKPULSE_USER_NAME", "NAGA POOJITH")
    monkeypatch.setenv("TASKPULSE_DASHBOARD_URL", "http://localhost:8501")

    base_due = datetime(2026, 11, 28, 18, 0, tzinfo=IST)
    cases = [
        ("upcoming", "Your Task Reminder", "Upcoming Reminder", "pending", "high", "High Priority"),
        ("due_today", "Task Due Today", "Due Today", "in_progress", "medium", "Medium Priority"),
        ("overdue", "Overdue Task Notification", "Overdue", "pending", "low", "Low Priority"),
        ("completed", "Task Completion Confirmation", "Completed", "completed", "high", "High Priority"),
    ]

    for email_type, expected_heading, expected_badge, status, priority, expected_prio in cases:
        rendered = email_templates.render_task_email(
            {
                "title": f"Sample {email_type} Task",
                "description": "Verify MCP sync and email notification formatting.",
                "due_at": base_due,
                "priority": priority,
                "status": status,
            },
            email_type=email_type,
        )
        assert rendered.email_type == email_type
        assert expected_heading in rendered.html_body
        assert expected_badge in rendered.html_body
        assert expected_prio in rendered.html_body
        assert "Hello NAGA POOJITH," in rendered.html_body
        assert "Stay on track. Never miss a moment." in rendered.html_body
        assert "Open TASKPULSE" in rendered.html_body
        assert 'href="http://localhost:8501"' in rendered.html_body
        assert "#6C5CE7" in rendered.html_body
        assert "#252B50" in rendered.html_body
        assert "#F5F6FC" in rendered.html_body
        assert "#FFFFFF" in rendered.html_body
        assert 'cid:taskpulse-logo' in rendered.html_body
        assert "taskpulse-logo" in rendered.inline_images
        assert rendered.inline_images["taskpulse-logo"].exists()
        assert f"Sample {email_type} Task" in rendered.text_body
        assert "http://localhost:8501" in rendered.text_body


def test_email_escapes_html_injection_and_handles_missing_fields(monkeypatch, tmp_path):
    monkeypatch.setenv("TASKPULSE_USER_NAME", "<script>bad()</script>")
    monkeypatch.setenv("TASKPULSE_DASHBOARD_URL", "javascript:alert(1)")

    missing_logo = tmp_path / "does_not_exist.png"
    rendered = email_templates.render_task_email(
        {
            "title": '<img src=x onerror=alert("xss")>',
            "description": None,
            "due_at": None,
            "priority": "unknown",
            "status": None,
        },
        email_type="upcoming",
        logo_path=missing_logo,
    )

    assert "<script>bad()</script>" not in rendered.html_body
    assert '<img src=x onerror=alert("xss")>' not in rendered.html_body
    assert "&lt;script&gt;bad()&lt;/script&gt;" in rendered.html_body
    assert "&lt;img src=x onerror=alert(&quot;xss&quot;)&gt;" in rendered.html_body
    assert 'href="http://localhost:8501"' in rendered.html_body
    assert "No additional description provided." in rendered.html_body
    assert "No deadline scheduled" in rendered.html_body
    assert "Medium Priority" in rendered.html_body
    assert "Pending" in rendered.html_body
    assert rendered.inline_images == {}
    assert ">TP</div>" in rendered.html_body


def test_classify_reminder_email_type_in_ist():
    ref = datetime(2026, 11, 27, 14, 0, tzinfo=IST)
    assert email_templates.classify_reminder_email_type(ref + timedelta(days=1), "pending", now=ref) == "upcoming"
    assert email_templates.classify_reminder_email_type(ref + timedelta(hours=3), "pending", now=ref) == "due_today"
    assert email_templates.classify_reminder_email_type(ref - timedelta(minutes=10), "in_progress", now=ref) == "overdue"
    assert email_templates.classify_reminder_email_type(ref + timedelta(days=1), "completed", now=ref) == "completed"


def test_send_task_notification_email_uses_mocked_gmail(monkeypatch):
    sent_payload = {}

    def fake_send(**kwargs):
        sent_payload.update(kwargs)
        return {"success": True, "message_id": "mock-id"}

    monkeypatch.setenv("TASKPULSE_NOTIFICATION_EMAIL", "owner@example.com")
    monkeypatch.setattr(reminder_service, "send_email", fake_send)

    result = reminder_service.send_task_notification_email(
        {
            "title": "Submit Final Capstone",
            "description": "All tests green.",
            "due_at": datetime(2026, 11, 29, 10, 0, tzinfo=IST),
            "priority": "high",
            "status": "completed",
        },
        email_type="completed",
    )
    assert result["success"] is True
    assert result["email_type"] == "completed"
    assert sent_payload["to_email"] == "owner@example.com"
    assert "Task Completed: Submit Final Capstone" == sent_payload["subject"]
    assert "Task Completion Confirmation" in sent_payload["html_body"]
    assert "Completed" in sent_payload["html_body"]
    assert "taskpulse-logo" in sent_payload["inline_images"]


def test_default_greeting_includes_naga_poojith(monkeypatch):
    monkeypatch.delenv("TASKPULSE_USER_NAME", raising=False)
    rendered_unset = email_templates.render_task_email({"title": "Check Greeting"})
    assert "Hello NAGA POOJITH," in rendered_unset.html_body
    assert "Hello NAGA POOJITH," in rendered_unset.text_body

    monkeypatch.setenv("TASKPULSE_USER_NAME", "Workspace")
    rendered_workspace = email_templates.render_task_email({"title": "Check Greeting"})
    assert "Hello NAGA POOJITH," in rendered_workspace.html_body
    assert "Hello NAGA POOJITH," in rendered_workspace.text_body
