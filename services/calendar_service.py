import logging
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httplib2
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

logger = logging.getLogger("taskpulse.calendar")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CREDENTIALS_FILE = PROJECT_ROOT / "credentials.json"
TOKEN_FILE = PROJECT_ROOT / "token.json"

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
IST = ZoneInfo("Asia/Kolkata")


def get_calendar_service(allow_interactive: bool = False):
    """Return an authenticated Google Calendar API service client."""
    credentials = None

    if TOKEN_FILE.exists():
        credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")

    if not credentials or not credentials.valid:
        if not CREDENTIALS_FILE.exists():
            raise FileNotFoundError("Google OAuth credentials.json was not found in the project root.")
        if not allow_interactive:
            raise GoogleAuthError(
                "Google Calendar authorization is missing or expired. Reauthorize locally via python -m services.calendar_service."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
        credentials = flow.run_local_server(port=0, prompt="consent")
        TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")

    http_client = AuthorizedHttp(credentials, http=httplib2.Http(timeout=15))
    return build("calendar", "v3", http=http_client, cache_discovery=False)


def check_calendar_connection() -> dict[str, str]:
    """Perform a read-only check against the Google Calendar API."""
    checked_at = datetime.now(IST).isoformat()
    if not CREDENTIALS_FILE.exists() or not TOKEN_FILE.exists():
        return {
            "status": "Not configured",
            "message": "Google OAuth credentials or token.json is missing.",
            "checked_at": checked_at,
        }

    try:
        credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
            TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")
        if not credentials.valid:
            return {
                "status": "Disconnected",
                "message": "Google Calendar authorization expired; reauthorization required.",
                "checked_at": checked_at,
            }

        service = build(
            "calendar",
            "v3",
            http=AuthorizedHttp(credentials, http=httplib2.Http(timeout=8)),
            cache_discovery=False,
        )
        service.events().list(
            calendarId="primary",
            maxResults=1,
            timeMin=datetime.now(IST).isoformat(),
        ).execute()
        return {
            "status": "Connected",
            "message": "Google Calendar API responded successfully.",
            "checked_at": checked_at,
        }
    except (HttpError, GoogleAuthError, OSError, ValueError) as exc:
        logger.warning("Calendar connection check failed: %s", type(exc).__name__)
        return {
            "status": "Disconnected",
            "message": "Google Calendar health check failed.",
            "checked_at": checked_at,
        }


def convert_datetime(value) -> datetime:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        value = datetime.fromisoformat(cleaned)
    if value.tzinfo is None:
        return value.replace(tzinfo=IST)
    return value.astimezone(IST)


def create_event(summary, start_time, end_time, description=""):
    try:
        service = get_calendar_service(allow_interactive=False)
        start = convert_datetime(start_time)
        end = convert_datetime(end_time)

        if end <= start:
            return {"success": False, "message": "Event end time must be after start time."}

        event_body = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"},
            "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Kolkata"},
        }
        event = service.events().insert(calendarId="primary", body=event_body).execute()
        return {
            "success": True,
            "message": "Calendar event created successfully!",
            "event_id": event["id"],
            "event_link": event.get("htmlLink"),
            "event_title": event.get("summary"),
        }
    except HttpError as error:
        return {
            "success": False,
            "message": f"Calendar API error ({error.resp.status}).",
            "error_code": error.resp.status,
        }
    except (GoogleAuthError, FileNotFoundError, ValueError, OSError) as error:
        return {"success": False, "message": str(error)}


def list_events(max_results: int = 20):
    try:
        if not 1 <= max_results <= 250:
            return {"success": False, "message": "max_results must be between 1 and 250."}

        service = get_calendar_service(allow_interactive=False)
        result = (
            service.events()
            .list(
                calendarId="primary",
                maxResults=max_results,
                singleEvents=True,
                orderBy="startTime",
                timeMin=datetime.now(IST).isoformat(),
            )
            .execute()
        )

        formatted_events = []
        for event in result.get("items", []):
            start = event.get("start", {})
            end = event.get("end", {})
            formatted_events.append(
                {
                    "event_id": event.get("id"),
                    "title": event.get("summary", "Untitled event"),
                    "description": event.get("description", ""),
                    "start": start.get("dateTime", start.get("date")),
                    "end": end.get("dateTime", end.get("date")),
                    "event_link": event.get("htmlLink"),
                }
            )
        return {"success": True, "count": len(formatted_events), "events": formatted_events}
    except HttpError as error:
        return {
            "success": False,
            "message": f"Calendar API error ({error.resp.status}).",
            "error_code": error.resp.status,
        }
    except (GoogleAuthError, FileNotFoundError, ValueError, OSError) as error:
        return {"success": False, "message": str(error)}


def get_event(event_id: str):
    """Retrieve a single Google Calendar event by ID."""
    try:
        if not event_id or not event_id.strip():
            return {"success": False, "message": "Event ID is required."}
        service = get_calendar_service(allow_interactive=False)
        event = service.events().get(calendarId="primary", eventId=event_id.strip()).execute()
        start = event.get("start", {})
        end = event.get("end", {})
        return {
            "success": True,
            "event": {
                "event_id": event.get("id"),
                "title": event.get("summary", "Untitled event"),
                "description": event.get("description", ""),
                "start": start.get("dateTime", start.get("date")),
                "end": end.get("dateTime", end.get("date")),
                "status": event.get("status", "confirmed"),
                "event_link": event.get("htmlLink"),
            },
        }
    except HttpError as error:
        return {
            "success": False,
            "message": f"Calendar API error ({error.resp.status}).",
            "error_code": error.resp.status,
        }
    except (GoogleAuthError, FileNotFoundError, ValueError, OSError) as error:
        return {"success": False, "message": str(error)}


def update_event(event_id, summary=None, description=None, start_time=None, end_time=None):
    try:
        service = get_calendar_service(allow_interactive=False)
        event = service.events().get(calendarId="primary", eventId=event_id).execute()

        if summary is not None:
            event["summary"] = summary
        if description is not None:
            event["description"] = description
        if start_time is not None:
            start = convert_datetime(start_time)
            event["start"] = {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"}
        if end_time is not None:
            end = convert_datetime(end_time)
            event["end"] = {"dateTime": end.isoformat(), "timeZone": "Asia/Kolkata"}

        current_start = convert_datetime(event["start"].get("dateTime", event["start"].get("date")))
        current_end = convert_datetime(event["end"].get("dateTime", event["end"].get("date")))

        if current_end <= current_start:
            return {"success": False, "message": "Event end time must be after start time."}

        updated = service.events().update(calendarId="primary", eventId=event_id, body=event).execute()
        return {
            "success": True,
            "message": "Calendar event updated successfully!",
            "event_id": updated["id"],
            "event_title": updated.get("summary"),
            "event_link": updated.get("htmlLink"),
        }
    except HttpError as error:
        return {
            "success": False,
            "message": f"Calendar API error ({error.resp.status}).",
            "error_code": error.resp.status,
        }
    except (GoogleAuthError, FileNotFoundError, ValueError, OSError) as error:
        return {"success": False, "message": str(error)}


def delete_event(event_id):
    try:
        service = get_calendar_service(allow_interactive=False)
        service.events().delete(calendarId="primary", eventId=event_id).execute()
        return {
            "success": True,
            "message": "Calendar event deleted successfully!",
            "event_id": event_id,
        }
    except HttpError as error:
        return {
            "success": False,
            "message": f"Calendar API error ({error.resp.status}).",
            "error_code": error.resp.status,
        }
    except (GoogleAuthError, FileNotFoundError, ValueError, OSError) as error:
        return {"success": False, "message": str(error)}


if __name__ == "__main__":
    interactive = sys.stdin.isatty()
    service = get_calendar_service(allow_interactive=interactive)
    res = service.events().list(calendarId="primary", maxResults=5, singleEvents=True, orderBy="startTime").execute()
    print(f"Google Calendar connected. Upcoming sample count: {len(res.get('items', []))}")
