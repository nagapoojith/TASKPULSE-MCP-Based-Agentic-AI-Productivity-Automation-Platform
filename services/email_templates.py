"""Reusable, email-safe HTML and plain-text notification templates for TASKPULSE."""

from __future__ import annotations

import base64
import html
import os
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
# Brand mark asset located at app/assets/taskpulse_icon.png; swap path or set TASKPULSE_EMAIL_LOGO_URL to customize.
DEFAULT_LOGO_PATH = PROJECT_ROOT / "app" / "assets" / "taskpulse_icon.png"
DEFAULT_DASHBOARD_URL = "http://localhost:8501"
DEFAULT_RECIPIENT_NAME = "NAGA POOJITH"
IST = ZoneInfo("Asia/Kolkata")

BRAND_PRIMARY = "#6C5CE7"
BRAND_DARK_NAVY = "#252B50"
BRAND_BG = "#F5F6FC"
BRAND_WHITE = "#FFFFFF"

EMAIL_TYPE_CONFIG: dict[str, dict[str, str]] = {
    "upcoming": {
        "badge": "Upcoming Reminder",
        "badge_bg": "#EFEFFE",
        "badge_fg": "#5B4AE6",
        "badge_border": "#D8D3FC",
        "accent": BRAND_PRIMARY,
        "heading": "Your Task Reminder",
        "subject_prefix": "Task Reminder",
        "lead": (
            "This is a friendly reminder for your upcoming task. "
            "Review the details below so everything stays on track."
        ),
        "footer_note": "Scheduled ahead of your deadline to help you plan calmly.",
    },
    "due_today": {
        "badge": "Due Today",
        "badge_bg": "#FEF3C7",
        "badge_fg": "#B45309",
        "badge_border": "#FDE68A",
        "accent": "#D97706",
        "heading": "Task Due Today",
        "subject_prefix": "Due Today",
        "lead": (
            "Heads up — this task is due today. Take a moment to wrap it up "
            "before your scheduled deadline."
        ),
        "footer_note": "Sent because this task deadline falls on today's schedule.",
    },
    "overdue": {
        "badge": "Overdue",
        "badge_bg": "#FEE2E2",
        "badge_fg": "#B91C1C",
        "badge_border": "#FECACA",
        "accent": "#DC2626",
        "heading": "Overdue Task Notification",
        "subject_prefix": "Overdue Task",
        "lead": (
            "The scheduled deadline for this task has passed. Open TASKPULSE to "
            "complete the task or update its target date."
        ),
        "footer_note": "Marked overdue because the deadline passed while still active.",
    },
    "completed": {
        "badge": "Completed",
        "badge_bg": "#DCFCE7",
        "badge_fg": "#15803D",
        "badge_border": "#BBF7D0",
        "accent": "#10B981",
        "heading": "Task Completion Confirmation",
        "subject_prefix": "Task Completed",
        "lead": (
            "Nice work! This task has been marked as completed, and any pending "
            "reminders for it have been automatically cleared."
        ),
        "footer_note": "Confirmation of task completion synchronized across TASKPULSE.",
    },
}

PRIORITY_STYLES: dict[str, tuple[str, str, str, str]] = {
    "high": ("High", "#FEE2E2", "#B91C1C", "#FECACA"),
    "medium": ("Medium", "#FEF3C7", "#B45309", "#FDE68A"),
    "low": ("Low", "#DBEAFE", "#1D4ED8", "#BFDBFE"),
}

STATUS_STYLES: dict[str, tuple[str, str, str, str]] = {
    "completed": ("Completed", "#DCFCE7", "#15803D", "#BBF7D0"),
    "in_progress": ("In Progress", "#EDE9FE", "#5B21B6", "#DDD6FE"),
    "overdue": ("Overdue", "#FEE2E2", "#B91C1C", "#FECACA"),
    "pending": ("Pending", "#F1F5F9", "#334155", "#CBD5E1"),
}


@dataclass(frozen=True)
class RenderedEmail:
    """Rendered email payload with HTML, plain-text fallback, and optional inline CID images."""

    email_type: str
    subject: str
    text_body: str
    html_body: str
    inline_images: dict[str, Path]


def get_dashboard_url(explicit_url: str | None = None) -> str:
    """Return a validated http(s) dashboard URL for email CTA links."""
    raw = (
        explicit_url
        or os.getenv("TASKPULSE_DASHBOARD_URL", "").strip()
        or DEFAULT_DASHBOARD_URL
    )
    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return raw.rstrip("/")
    return DEFAULT_DASHBOARD_URL


def get_recipient_name(explicit_name: str | None = None) -> str:
    """Return workspace user display name, defaulting to NAGA POOJITH when unset."""
    candidate = (explicit_name or os.getenv("TASKPULSE_USER_NAME", "")).strip()
    if candidate.lower() in ("", "workspace"):
        return DEFAULT_RECIPIENT_NAME
    return candidate


def _format_due_ist(due_at: Any) -> tuple[str, datetime | None]:
    """Normalize due date to Asia/Kolkata (IST) for consistent display."""
    if not due_at:
        return "No deadline scheduled", None

    parsed: datetime | None = None
    if isinstance(due_at, datetime):
        parsed = due_at
    else:
        try:
            parsed = datetime.fromisoformat(str(due_at).replace("Z", "+00:00"))
        except ValueError:
            return str(due_at), None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST)
    else:
        parsed = parsed.astimezone(IST)
    return parsed.strftime("%a, %b %d, %Y at %I:%M %p IST"), parsed


def classify_reminder_email_type(
    due_at: Any,
    status: str | None = None,
    now: datetime | None = None,
) -> str:
    """Determine which notification template matches the task's current timing and state."""
    norm_status = str(status or "").strip().lower()
    if norm_status == "completed":
        return "completed"

    _, due_ist = _format_due_ist(due_at)
    if due_ist is None:
        return "upcoming"

    ref = now.astimezone(IST) if now and now.tzinfo else (now.replace(tzinfo=IST) if now else datetime.now(IST))
    if due_ist < ref:
        return "overdue"
    if due_ist.date() == ref.date():
        return "due_today"
    return "upcoming"


@lru_cache(maxsize=4)
def _encoded_logo_data_uri(path_str: str) -> str:
    data = Path(path_str).read_bytes()
    return f"data:image/png;base64,{base64.b64encode(data).decode('ascii')}"


def _resolve_logo(logo_mode: str = "cid", logo_path: Path | None = None) -> tuple[str | None, dict[str, Path]]:
    """Resolve logo image reference for email MIME attachments or standalone HTML previews."""
    external_url = os.getenv("TASKPULSE_EMAIL_LOGO_URL", "").strip()
    if external_url:
        parsed = urlparse(external_url)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return external_url, {}

    target = logo_path or DEFAULT_LOGO_PATH
    if not target.exists() or not target.is_file():
        return None, {}

    if logo_mode == "data_uri":
        return _encoded_logo_data_uri(str(target)), {}
    return "cid:taskpulse-logo", {"taskpulse-logo": target}


def _pill_html(label: str, bg: str, fg: str, border: str) -> str:
    return (
        f'<span style="display:inline-block;padding:4px 11px;border-radius:999px;'
        f'font-size:12px;font-weight:600;line-height:1.4;letter-spacing:0.01em;'
        f'background-color:{bg};color:{fg};border:1px solid {border};">'
        f"{html.escape(label, quote=True)}</span>"
    )


def _normalize_priority(raw_priority: Any) -> tuple[str, str, str, str]:
    key = str(raw_priority or "medium").strip().lower()
    return PRIORITY_STYLES.get(key, PRIORITY_STYLES["medium"])


def _normalize_status(raw_status: Any, email_type: str) -> tuple[str, str, str, str]:
    key = str(raw_status or "").strip().lower()
    if email_type == "completed":
        return STATUS_STYLES["completed"]
    if email_type == "overdue" and key in ("", "pending", "in_progress", "overdue"):
        return STATUS_STYLES["overdue"]
    return STATUS_STYLES.get(key, STATUS_STYLES["pending"])


def render_task_email(
    task: Mapping[str, Any],
    email_type: str = "upcoming",
    *,
    dashboard_url: str | None = None,
    recipient_name: str | None = None,
    logo_mode: str = "cid",
    logo_path: Path | None = None,
) -> RenderedEmail:
    """Build branded responsive HTML and plain-text notification content for a task."""
    normalized_type = email_type if email_type in EMAIL_TYPE_CONFIG else "upcoming"
    cfg = EMAIL_TYPE_CONFIG[normalized_type]

    raw_title = str(task.get("title") or "").strip() or "Untitled Task"
    raw_description = str(task.get("description") or "").strip()
    due_display, _ = _format_due_ist(task.get("due_at"))
    prio_label, prio_bg, prio_fg, prio_bd = _normalize_priority(task.get("priority"))
    status_label, status_bg, status_fg, status_bd = _normalize_status(task.get("status"), normalized_type)
    safe_url = get_dashboard_url(dashboard_url)
    name = get_recipient_name(recipient_name)

    greeting_text = f"Hello {name}," if name else "Hello,"
    subject = f"{cfg['subject_prefix']}: {raw_title}".replace("\r", " ").replace("\n", " ")

    safe_greeting = html.escape(greeting_text, quote=True)
    safe_heading = html.escape(cfg["heading"], quote=True)
    safe_lead = html.escape(cfg["lead"], quote=True)
    safe_title = html.escape(raw_title, quote=True)
    safe_desc = html.escape(raw_description or "No additional description provided.", quote=True)
    safe_due = html.escape(due_display, quote=True)
    safe_href = html.escape(safe_url, quote=True)
    safe_footer_note = html.escape(cfg["footer_note"], quote=True)

    type_pill = _pill_html(cfg["badge"], cfg["badge_bg"], cfg["badge_fg"], cfg["badge_border"])
    priority_pill = _pill_html(f"{prio_label} Priority", prio_bg, prio_fg, prio_bd)
    status_pill = _pill_html(status_label, status_bg, status_fg, status_bd)

    logo_src, inline_images = _resolve_logo(logo_mode=logo_mode, logo_path=logo_path)
    if logo_src:
        logo_block = (
            f'<img src="{html.escape(logo_src, quote=True)}" width="46" height="46" '
            f'alt="TASKPULSE" '
            f'style="display:block;width:46px;height:46px;border-radius:50%;border:0;outline:none;'
            f'font-family:Segoe UI,Arial,sans-serif;font-size:14px;font-weight:700;color:#FFFFFF;" />'
        )
    else:
        # Placeholder monogram shown only when app/assets/taskpulse_icon.png is unavailable.
        logo_block = (
            '<div style="width:46px;height:46px;line-height:46px;text-align:center;'
            f'border-radius:50%;background-color:{BRAND_PRIMARY};color:#FFFFFF;'
            'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;'
            'font-size:16px;font-weight:700;letter-spacing:0.5px;">TP</div>'
        )

    preheader = html.escape(
        f"{cfg['badge']} · {raw_title} ({prio_label} Priority · {due_display})",
        quote=True,
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml">
<head>
  <meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(subject, quote=True)}</title>
  <style type="text/css">
    @media only screen and (max-width: 620px) {{
      .tp-outer {{ padding: 14px 10px !important; }}
      .tp-shell-wrap {{ max-width: 100% !important; width: 100% !important; }}
      .tp-header {{ padding: 20px 18px !important; }}
      .tp-body {{ padding: 22px 18px !important; }}
      .tp-card {{ padding: 16px 15px !important; }}
      .tp-footer {{ padding: 16px 18px !important; }}
      .tp-title {{ font-size: 19px !important; }}
      .tp-task-title {{ font-size: 16px !important; }}
      .tp-btn {{ display: block !important; width: 100% !important; text-align: center !important; box-sizing: border-box !important; }}
      .tp-meta-label, .tp-meta-val {{ display: block !important; width: 100% !important; padding-top: 2px !important; padding-bottom: 4px !important; }}
    }}
  </style>
</head>
<body style="margin:0;padding:0;background-color:{BRAND_BG};-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%;">
  <div style="display:none;font-size:1px;line-height:1px;max-height:0px;max-width:0px;opacity:0;overflow:hidden;mso-hide:all;">
    {preheader}
  </div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;background-color:{BRAND_BG};margin:0;padding:0;">
    <tr>
      <td align="center" class="tp-outer" style="padding:32px 16px;">
        <!--[if (gte mso 9)|(IE)]>
        <table role="presentation" width="600" align="center" cellpadding="0" cellspacing="0" border="0"><tr><td>
        <![endif]-->
        <div class="tp-shell-wrap" style="width:100%;max-width:600px;margin:0 auto;">
        <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:600px;table-layout:fixed;background-color:{BRAND_WHITE};border-radius:14px;border:1px solid #E2E6F3;overflow:hidden;border-collapse:separate;">
          <!-- Brand Header -->
          <tr>
            <td class="tp-header" style="background-color:{BRAND_DARK_NAVY};padding:24px 32px;border-bottom:4px solid {BRAND_PRIMARY};">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                  <td width="58" valign="middle" style="width:58px;padding-right:14px;">
                    {logo_block}
                  </td>
                  <td valign="middle">
                    <div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;font-size:20px;font-weight:800;letter-spacing:0.8px;color:{BRAND_WHITE};line-height:1.2;">
                      TASKPULSE
                    </div>
                    <div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;font-size:12px;font-weight:400;color:#C7D2FE;line-height:1.4;margin-top:3px;">
                      Stay on track. Never miss a moment.
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Main Body -->
          <tr>
            <td class="tp-body" style="background-color:{BRAND_WHITE};padding:30px 32px 26px 32px;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;color:#1F2937;">
              <div style="margin-bottom:14px;">
                {type_pill}
              </div>
              <h1 class="tp-title" style="margin:0 0 12px 0;font-size:22px;font-weight:700;line-height:1.3;color:{BRAND_DARK_NAVY};">
                {safe_heading}
              </h1>
              <p style="margin:0 0 10px 0;font-size:15px;line-height:1.6;color:#334155;">
                {safe_greeting}
              </p>
              <p style="margin:0 0 22px 0;font-size:15px;line-height:1.6;color:#475569;">
                {safe_lead}
              </p>

              <!-- Task Detail Card -->
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;background-color:{BRAND_BG};border:1px solid #E2E6F3;border-left:4px solid {cfg['accent']};border-radius:10px;border-collapse:separate;">
                <tr>
                  <td class="tp-card" style="padding:20px 22px;">
                    <div style="font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:0.08em;color:#64748B;margin-bottom:6px;">
                      Task Details
                    </div>
                    <div class="tp-task-title" style="font-size:18px;font-weight:700;line-height:1.35;color:{BRAND_DARK_NAVY};margin-bottom:8px;word-break:break-word;">
                      {safe_title}
                    </div>
                    <div style="font-size:14px;line-height:1.55;color:#475569;margin-bottom:16px;word-break:break-word;">
                      {safe_desc}
                    </div>

                    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;border-top:1px solid #DDE2F0;">
                      <tr>
                        <td class="tp-meta-label" width="130" valign="middle" style="padding:11px 8px 6px 0;font-size:13px;font-weight:600;color:#64748B;">
                          Due Date &amp; Time
                        </td>
                        <td class="tp-meta-val" valign="middle" style="padding:11px 0 6px 0;font-size:13px;font-weight:600;color:{BRAND_DARK_NAVY};">
                          {safe_due}
                        </td>
                      </tr>
                      <tr>
                        <td class="tp-meta-label" width="130" valign="middle" style="padding:6px 8px;padding-left:0;font-size:13px;font-weight:600;color:#64748B;">
                          Priority
                        </td>
                        <td class="tp-meta-val" valign="middle" style="padding:6px 0;">
                          {priority_pill}
                        </td>
                      </tr>
                      <tr>
                        <td class="tp-meta-label" width="130" valign="middle" style="padding:6px 8px 0 0;font-size:13px;font-weight:600;color:#64748B;">
                          Status
                        </td>
                        <td class="tp-meta-val" valign="middle" style="padding:6px 0 0 0;">
                          {status_pill}
                        </td>
                      </tr>
                    </table>
                  </td>
                </tr>
              </table>

              <!-- Primary CTA -->
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:26px;">
                <tr>
                  <td align="left">
                    <a class="tp-btn" href="{safe_href}" target="_blank" rel="noopener noreferrer"
                       style="display:inline-block;background-color:{BRAND_PRIMARY};color:{BRAND_WHITE};font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;font-size:15px;font-weight:600;line-height:1.2;text-decoration:none;padding:13px 26px;border-radius:8px;">
                      Open TASKPULSE
                    </a>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td class="tp-footer" style="background-color:{BRAND_BG};padding:18px 32px;border-top:1px solid #E2E6F3;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Arial,sans-serif;">
              <div style="font-size:13px;font-weight:700;color:{BRAND_DARK_NAVY};line-height:1.4;">
                TASKPULSE &middot; Stay on track. Never miss a moment.
              </div>
              <div style="font-size:12px;color:#64748B;line-height:1.5;margin-top:4px;">
                {safe_footer_note}
              </div>
            </td>
          </tr>
        </table>
        </div>
        <!--[if (gte mso 9)|(IE)]>
        </td></tr></table>
        <![endif]-->
      </td>
    </tr>
  </table>
</body>
</html>"""

    text_body = (
        f"TASKPULSE — {cfg['heading']}\n"
        f"{cfg['badge']}\n"
        "========================================\n\n"
        f"{greeting_text}\n\n"
        f"{cfg['lead']}\n\n"
        "TASK DETAILS\n"
        "----------------------------------------\n"
        f"Title: {raw_title}\n"
        f"Description: {raw_description or 'No additional description provided.'}\n"
        f"Due Date & Time: {due_display}\n"
        f"Priority: {prio_label}\n"
        f"Status: {status_label}\n"
        "----------------------------------------\n\n"
        f"Open TASKPULSE: {safe_url}\n\n"
        "TASKPULSE — Stay on track. Never miss a moment.\n"
    )

    return RenderedEmail(
        email_type=normalized_type,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        inline_images=inline_images,
    )
