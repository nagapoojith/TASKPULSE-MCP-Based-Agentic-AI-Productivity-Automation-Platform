import base64
import email
from pathlib import Path

from google.auth.exceptions import GoogleAuthError

from services import gmail_service


class FakeExec:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class FakeMessages:
    def send(self, userId, body):
        assert userId == "me"
        assert "raw" in body
        return FakeExec({"id": "msg-123"})

    def list(self, userId, maxResults):
        return FakeExec({"messages": [{"id": "msg-1"}]})

    def get(self, userId, id, format, metadataHeaders):
        return FakeExec({
            "id": id,
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "Task Reminder: AI Project"},
                    {"name": "From", "value": "me@example.com"},
                    {"name": "Date", "value": "Fri, 27 Nov 2026 09:00:00 +0530"},
                ]
            },
        })


class FakeUsers:
    def getProfile(self, userId):
        return FakeExec({"emailAddress": "me@example.com"})

    def messages(self):
        return FakeMessages()


class FakeGmailApi:
    def users(self):
        return FakeUsers()


def test_gmail_send_and_list_mocked(monkeypatch):
    monkeypatch.setattr(gmail_service, "get_gmail_service", lambda allow_interactive=False: FakeGmailApi())

    bad_email = gmail_service.send_email("not-an-email", "Subj", "Body")
    assert bad_email["success"] is False

    sent = gmail_service.send_email("user@example.com", "Reminder", "Task is due soon")
    assert sent["success"] is True
    assert sent["message_id"] == "msg-123"

    listed = gmail_service.list_recent_emails(5)
    assert listed["success"] is True
    assert listed["emails"][0]["subject"] == "Task Reminder: AI Project"

    invalid_limit = gmail_service.list_recent_emails(500)
    assert invalid_limit["success"] is False


def test_gmail_persists_refreshed_token(monkeypatch, tmp_path):
    creds_file = tmp_path / "credentials.json"
    token_file = tmp_path / "gmail_token.json"
    creds_file.write_text('{"installed": {}}', encoding="utf-8")
    token_file.write_text('{"token": "old"}', encoding="utf-8")

    monkeypatch.setattr(gmail_service, "CREDENTIALS_FILE", creds_file)
    monkeypatch.setattr(gmail_service, "TOKEN_FILE", token_file)

    class FakeCreds:
        expired = True
        refresh_token = "refresh-tok"
        valid = True

        def refresh(self, request):
            self.expired = False

        def to_json(self):
            return '{"token": "new-refreshed"}'

    monkeypatch.setattr(gmail_service.Credentials, "from_authorized_user_file", lambda *a, **k: FakeCreds())
    monkeypatch.setattr(gmail_service, "build", lambda *a, **k: FakeGmailApi())

    svc = gmail_service.get_gmail_service(allow_interactive=False)
    assert svc is not None
    assert "new-refreshed" in token_file.read_text(encoding="utf-8")


def test_gmail_handles_missing_files_and_auth_error(monkeypatch, tmp_path):
    monkeypatch.setattr(gmail_service, "CREDENTIALS_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(gmail_service, "TOKEN_FILE", tmp_path / "missing_tok.json")

    status = gmail_service.check_gmail_connection()
    assert status["status"] == "Not configured"

    def fail_auth(**kwargs):
        raise GoogleAuthError("Revoked")

    monkeypatch.setattr(gmail_service, "get_gmail_service", fail_auth)
    res = gmail_service.send_email("a@example.com", "Hi", "Body")
    assert res["success"] is False
    assert res["error_type"] == "GoogleAuthError"


def test_gmail_send_html_with_inline_logo_mime(monkeypatch, tmp_path):
    captured = {}

    class CaptureMessages(FakeMessages):
        def send(self, userId, body):
            captured["raw"] = body["raw"]
            return FakeExec({"id": "msg-html-1"})

    class CaptureUsers(FakeUsers):
        def messages(self):
            return CaptureMessages()

    class CaptureApi:
        def users(self):
            return CaptureUsers()

    logo_file = tmp_path / "logo.png"
    logo_bytes = b"\x89PNG\r\n\x1a\nfakepngbytes"
    logo_file.write_bytes(logo_bytes)

    monkeypatch.setattr(gmail_service, "get_gmail_service", lambda allow_interactive=False: CaptureApi())
    res = gmail_service.send_email(
        to_email="user@example.com",
        subject="Task Reminder: Demo\r\nBcc: injected@bad.example",
        body="Plain text fallback",
        html_body='<html><body><img src="cid:taskpulse-logo"><p>Hello</p></body></html>',
        inline_images={"taskpulse-logo": logo_file},
    )
    assert res["success"] is True
    assert res["message_id"] == "msg-html-1"

    parsed = email.message_from_bytes(base64.urlsafe_b64decode(captured["raw"]))
    assert parsed["To"] == "user@example.com"
    assert "\n" not in parsed["Subject"] and "\r" not in parsed["Subject"]
    assert parsed.is_multipart()

    content_types = [part.get_content_type() for part in parsed.walk()]
    assert "text/plain" in content_types
    assert "text/html" in content_types
    assert "image/png" in content_types

    image_parts = [part for part in parsed.walk() if part.get_content_type() == "image/png"]
    assert image_parts[0]["Content-ID"] == "<taskpulse-logo>"
    assert image_parts[0].get_payload(decode=True) == logo_bytes
