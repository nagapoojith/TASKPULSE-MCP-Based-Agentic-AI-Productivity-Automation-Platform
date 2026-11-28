from google.auth.exceptions import GoogleAuthError

from services import calendar_service


class FakeExec:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class FakeEventsResource:
    def __init__(self):
        self.created = []

    def insert(self, calendarId, body):
        self.created.append(body)
        return FakeExec({"id": "ev-1", "summary": body["summary"], "htmlLink": "https://calendar.google.com/ev1"})

    def list(self, **kwargs):
        return FakeExec({
            "items": [{
                "id": "ev-1",
                "summary": "AI Demo",
                "description": "Pitch",
                "start": {"dateTime": "2026-12-01T17:00:00+05:30"},
                "end": {"dateTime": "2026-12-01T18:00:00+05:30"},
                "htmlLink": "https://calendar.google.com/ev1",
            }]
        })

    def get(self, calendarId, eventId):
        return FakeExec({
            "id": eventId,
            "summary": "AI Demo",
            "description": "",
            "start": {"dateTime": "2026-12-01T17:00:00+05:30"},
            "end": {"dateTime": "2026-12-01T18:00:00+05:30"},
        })

    def update(self, calendarId, eventId, body):
        return FakeExec({"id": eventId, "summary": body["summary"], "htmlLink": "https://calendar.google.com/ev1"})

    def delete(self, calendarId, eventId):
        return FakeExec({})


class FakeCalendarApi:
    def __init__(self):
        self._events = FakeEventsResource()

    def events(self):
        return self._events


def test_calendar_crud_with_mock_api(monkeypatch):
    monkeypatch.setattr(calendar_service, "get_calendar_service", lambda allow_interactive=False: FakeCalendarApi())

    created = calendar_service.create_event("AI Demo", "2026-12-01 17:00", "2026-12-01 18:00", "Pitch")
    assert created["success"] is True
    assert created["event_id"] == "ev-1"

    bad_range = calendar_service.create_event("Invalid", "2026-12-01 18:00", "2026-12-01 17:00")
    assert bad_range["success"] is False

    listed = calendar_service.list_events(max_results=5)
    assert listed["success"] is True
    assert listed["count"] == 1

    bad_max = calendar_service.list_events(max_results=999)
    assert bad_max["success"] is False

    updated = calendar_service.update_event("ev-1", summary="AI Demo Updated")
    assert updated["success"] is True

    deleted = calendar_service.delete_event("ev-1")
    assert deleted["success"] is True


def test_calendar_handles_missing_credentials_and_headless_auth(monkeypatch, tmp_path):
    monkeypatch.setattr(calendar_service, "CREDENTIALS_FILE", tmp_path / "missing_creds.json")
    monkeypatch.setattr(calendar_service, "TOKEN_FILE", tmp_path / "missing_token.json")

    status = calendar_service.check_calendar_connection()
    assert status["status"] == "Not configured"

    creds = tmp_path / "credentials.json"
    creds.write_text('{"installed": {}}', encoding="utf-8")
    monkeypatch.setattr(calendar_service, "CREDENTIALS_FILE", creds)

    res = calendar_service.list_events(5)
    assert res["success"] is False
    assert "reauthorize" in res["message"].lower()


def test_calendar_catches_google_auth_error(monkeypatch):
    def broken(**kwargs):
        raise GoogleAuthError("Token revoked")

    monkeypatch.setattr(calendar_service, "get_calendar_service", broken)
    res = calendar_service.create_event("Test", "2026-12-01 17:00", "2026-12-01 18:00")
    assert res["success"] is False
    assert "Token revoked" in res["message"]
