from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def convert_to_ist(value: str) -> datetime:
    """Parse an ISO/standard date-time string and normalize it to Asia/Kolkata."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError("Invalid date/time. Use YYYY-MM-DD HH:MM format.")
    if cleaned.endswith(" IST"):
        cleaned = cleaned[:-4].strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=IST)
        return parsed.astimezone(IST)
    except ValueError as exc:
        raise ValueError("Invalid date/time. Use YYYY-MM-DD HH:MM format.") from exc
