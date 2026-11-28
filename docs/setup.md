# TASKPULSE Local Setup Guide

## Prerequisites

- Python 3.11+
- Virtual environment (`venv`)
- Supabase PostgreSQL database with `tasks`, `calendar_events`, `reminders`, and `activity_logs` tables
- Google Gemini API key
- Google Cloud OAuth 2.0 Desktop Client credentials (`credentials.json`) with **Google Calendar API** and **Gmail API** enabled

## 1. Environment Installation

```powershell
# Activate existing virtual environment
.\venv\Scripts\Activate.ps1

# Production dependencies
python -m pip install -r requirements.txt

# Development & test dependencies (includes pytest and httpx)
python -m pip install -r requirements-dev.txt
```

## 2. Configure `.env`

Copy `.env.example` to `.env` and fill in your credentials (never commit `.env`):

```env
DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DATABASE
DATABASE_SSL_MODE=require
GEMINI_API_KEY=your-gemini-api-key
GEMINI_MODEL=gemini-3.5-flash-lite
TASKPULSE_NOTIFICATION_EMAIL=recipient@example.com
TASKPULSE_USER_NAME=YourName
TASKPULSE_REMINDER_HOURS=24
TASKPULSE_API_URL=http://127.0.0.1:8000
TASKPULSE_ENV=development
# Optional locally; required when TASKPULSE_ENV=production:
# TASKPULSE_API_TOKEN=your-strong-random-token
```

## 3. Google OAuth Setup (`credentials.json`, `token.json`, `gmail_token.json`)

Place your Google OAuth Desktop App `credentials.json` in the project root (`D:\MCP PROJECT\credentials.json`).

If `token.json` (Calendar) or `gmail_token.json` (Gmail) do not yet exist, run interactive consent once from a local terminal:

```powershell
python -m services.calendar_service
python -m services.gmail_service
```

Do not commit `credentials.json`, `token.json`, or `gmail_token.json`. They are ignored by `.gitignore`.

## 4. Running TASKPULSE Locally

Run each service in a dedicated PowerShell terminal from `D:\MCP PROJECT`:

**Terminal 1 — FastAPI Backend:**
```powershell
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

**Terminal 2 — Streamlit Dashboard:**
```powershell
python -m streamlit run app/dashboard.py --server.port 8501
```

**Terminal 3 — Reminder Worker (required for automated email delivery):**
```powershell
python -m services.reminder_service
```

**Optional Terminal 4 — CLI AI Agent:**
```powershell
python -m app.ai_agent
```

> **Note:** On Windows environments with Application Control policies blocking `venv\Scripts\*.exe` shims, always invoke commands via `python -m uvicorn`, `python -m streamlit`, and `python -m pytest`.
