import base64
import logging
import mimetypes
import os
import sys
from collections.abc import Mapping
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import httplib2
from dotenv import load_dotenv
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

logger = logging.getLogger("taskpulse.gmail")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

CREDENTIALS_FILE = PROJECT_ROOT / "credentials.json"
TOKEN_FILE = PROJECT_ROOT / "gmail_token.json"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]
IST = ZoneInfo("Asia/Kolkata")


def get_gmail_service(allow_interactive: bool = False):
    """Return an authenticated Gmail API client."""
    if not CREDENTIALS_FILE.exists():
        raise FileNotFoundError("Google OAuth credentials.json was not found in the project root.")

    credentials = None
    if TOKEN_FILE.exists():
        credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")

    if not credentials or not credentials.valid:
        if not allow_interactive:
            raise GoogleAuthError(
                "Gmail authorization is missing or expired. Reauthorize locally via python -m services.gmail_service."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
        credentials = flow.run_local_server(port=0, open_browser=True)
        TOKEN_FILE.write_text(credentials.to_json(), encoding="utf-8")

    http_client = AuthorizedHttp(credentials, http=httplib2.Http(timeout=15))
    return build("gmail", "v1", http=http_client, cache_discovery=False)


def check_gmail_connection() -> dict[str, str]:
    """Perform a read-only profile check against the Gmail API."""
    checked_at = datetime.now(IST).isoformat()
    if not CREDENTIALS_FILE.exists() or not TOKEN_FILE.exists():
        return {
            "status": "Not configured",
            "message": "Google OAuth credentials or gmail_token.json is missing.",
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
                "message": "Gmail authorization expired; reauthorization required.",
                "checked_at": checked_at,
            }

        service = build(
            "gmail",
            "v1",
            http=AuthorizedHttp(credentials, http=httplib2.Http(timeout=8)),
            cache_discovery=False,
        )
        service.users().getProfile(userId="me").execute()
        return {
            "status": "Connected",
            "message": "Gmail API responded successfully.",
            "checked_at": checked_at,
        }
    except (HttpError, GoogleAuthError, OSError, ValueError) as exc:
        logger.warning("Gmail connection check failed: %s", type(exc).__name__)
        return {
            "status": "Disconnected",
            "message": "Gmail health check failed.",
            "checked_at": checked_at,
        }


def test_gmail_connection():
    try:
        service = get_gmail_service(allow_interactive=False)
        profile = service.users().getProfile(userId="me").execute()
        return {
            "success": True,
            "message": "Gmail connected successfully!",
            "email": profile.get("emailAddress"),
        }
    except Exception as error:
        return {
            "success": False,
            "error_type": type(error).__name__,
            "message": str(error),
        }


def send_email(
    to_email: str,
    subject: str,
    body: str,
    *,
    html_body: str | None = None,
    inline_images: Mapping[str, Path] | None = None,
):
    if not to_email or "@" not in to_email:
        return {"success": False, "error_type": "ValueError", "message": "Invalid recipient email address."}

    try:
        service = get_gmail_service(allow_interactive=False)
        clean_subject = " ".join(str(subject or "TASKPULSE Notification").splitlines()).strip()
        message = EmailMessage()
        message.set_content(body)
        message["To"] = to_email
        message["Subject"] = clean_subject

        if html_body:
            message.add_alternative(html_body, subtype="html")
            if inline_images:
                payload = message.get_payload()
                if isinstance(payload, list) and len(payload) >= 2:
                    html_part = payload[1]
                    for cid_name, img_path in inline_images.items():
                        path_obj = Path(img_path)
                        if not path_obj.exists() or not path_obj.is_file():
                            continue
                        mime_type, _ = mimetypes.guess_type(str(path_obj))
                        if mime_type and "/" in mime_type:
                            maintype, subtype = mime_type.split("/", 1)
                        else:
                            maintype, subtype = "image", "png"
                        html_part.add_related(
                            path_obj.read_bytes(),
                            maintype=maintype,
                            subtype=subtype,
                            cid=f"<{cid_name}>",
                            filename=path_obj.name,
                            disposition="inline",
                        )

        encoded_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        result = service.users().messages().send(userId="me", body={"raw": encoded_message}).execute()
        return {
            "success": True,
            "message": "Email sent successfully!",
            "message_id": result.get("id"),
        }
    except (HttpError, GoogleAuthError, FileNotFoundError, OSError, ValueError) as error:
        logger.warning("Gmail send_email failed: %s", type(error).__name__)
        return {
            "success": False,
            "error_type": type(error).__name__,
            "message": str(error),
        }


def list_recent_emails(max_results: int = 10):
    try:
        if not isinstance(max_results, int) or not 1 <= max_results <= 100:
            raise ValueError("max_results must be between 1 and 100")

        service = get_gmail_service(allow_interactive=False)
        results = service.users().messages().list(userId="me", maxResults=max_results).execute()
        messages = results.get("messages", [])

        email_list = []
        for item in messages:
            email = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=item["id"],
                    format="metadata",
                    metadataHeaders=["Subject", "From", "Date"],
                )
                .execute()
            )
            headers = email.get("payload", {}).get("headers", [])
            details = {header["name"]: header["value"] for header in headers}
            email_list.append(
                {
                    "id": item["id"],
                    "subject": details.get("Subject", "No subject"),
                    "sender": details.get("From", "Unknown"),
                    "date": details.get("Date", "Unknown"),
                }
            )

        return {"success": True, "emails": email_list}
    except (HttpError, GoogleAuthError, FileNotFoundError, OSError, ValueError) as error:
        logger.warning("Gmail list_recent_emails failed: %s", type(error).__name__)
        return {
            "success": False,
            "error_type": type(error).__name__,
            "message": str(error),
        }


if __name__ == "__main__":
    interactive = sys.stdin.isatty()
    if interactive and not TOKEN_FILE.exists():
        get_gmail_service(allow_interactive=True)
    conn = test_gmail_connection()
    print(conn)
    target = os.getenv("TASKPULSE_NOTIFICATION_EMAIL") or os.getenv("TASKFLOW_NOTIFICATION_EMAIL")
    if conn.get("success") and target:
        print("Gmail ready for configured notification recipient.")
