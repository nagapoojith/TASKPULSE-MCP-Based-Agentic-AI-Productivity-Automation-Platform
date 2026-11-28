# TASKPULSE – AI-Powered Task & Reminder Automation

> **Stay on track. Never miss a moment.**

TASKPULSE is a full-stack Agentic AI productivity and task automation platform powered by **Google Gemini AI**, **Model Context Protocol (MCP)**, **FastAPI**, **Supabase PostgreSQL**, **Google Calendar**, **Gmail**, **APScheduler**, and a modern light-theme **Streamlit** dashboard.

---

## Problem Statement

Managing tasks, deadlines, calendar blocks, and timely reminders across disconnected apps leads to manual overhead, missed deadlines, and out-of-sync schedules. Creating a task in one tool rarely updates your calendar automatically or schedules and cancels email reminders cleanly when priorities or deadlines change.

## Solution

TASKPULSE unifies task management, calendar scheduling, and automated email reminders behind a single **shared workflow engine** exposed to both:
- An **Agentic AI Assistant** (Google Gemini + 9 MCP tools over `stdio`) that interprets natural-language requests in `Asia/Kolkata` (IST).
- A **light-theme SaaS Streamlit Dashboard** and **REST API** (FastAPI) where every create, update, completion, and deletion keeps Supabase, Google Calendar, and APScheduler/Gmail reminders completely synchronized.

---

## Key Features

- **Natural-Language AI Assistant (Gemini + MCP):** Create, list, filter, update, complete, and safely delete (with confirmation) tasks and Google Calendar events in conversational language.
- **9 Verified MCP Tools:** Full task lifecycle and standalone Google Calendar CRUD via `mcp.server.fastmcp`.
- **Automatic Google Calendar Synchronization:** Automatically creates, updates, self-heals missing remote events, and deletes task-linked calendar blocks (1-hour block ending at task deadline).
- **Automated Email Reminders:** Schedules configurable lead-time reminders (default 24 hours before due date), cancels pending reminders upon task completion or deletion, reschedules on deadline updates, and sends notifications via Gmail.
- **Real-Time Light-Theme Productivity Dashboard:** Live Supabase KPIs (Total, Completed, Pending, Overdue, Upcoming), Apache ECharts weekly completion & status/priority distribution charts, embedded AI Assistant panel, Calendar Sync card, Email Delivery Logs, and live System Status diagnostics across 6 clean views.
- **Strict Timezone & Security Controls:** Consistent `Asia/Kolkata` (IST) handling, Supabase RLS protection, constant-time Bearer token auth (`TASKPULSE_API_TOKEN`), and sanitized API error responses.

---

## Technology Stack

| Component | Technology |
| --- | --- |
| **AI & Agent Protocol** | Google Gemini (`google-genai`), Model Context Protocol (`mcp` FastMCP `stdio`) |
| **Backend API** | FastAPI, Uvicorn, Pydantic v2 |
| **Database** | Supabase PostgreSQL, SQLAlchemy 2, `pg8000` (TLS) |
| **Frontend Dashboard** | Streamlit (`st.navigation`, `st.echarts_chart`, `st.metric`) |
| **Google Integrations** | Google Calendar API v3, Gmail API v1 (`google-auth-oauthlib`, `google-api-python-client`) |
| **Scheduler** | APScheduler (`BlockingScheduler`) + PostgreSQL advisory locks |
| **Testing** | Pytest, FastAPI `TestClient`, Streamlit `AppTest` |

---

## Architecture

```mermaid
flowchart LR
    U[User] --> ST[Streamlit Dashboard<br/>app/dashboard.py]
    ST -->|HTTP + Bearer Auth| API[FastAPI Backend<br/>app/main.py]
    API --> AG[Gemini Agent<br/>app/agent_service.py]
    AG -->|stdio| MCP[MCP Server<br/>mcp_server/task_server.py]
    API --> WF[Shared Workflow<br/>services/task_workflow.py]
    MCP --> WF
    WF --> DB[(Supabase PostgreSQL)]
    WF --> GC[Google Calendar]
    WF --> REM[Reminder Scheduler]
    RW[Reminder Worker<br/>services/reminder_service.py] --> DB
    RW --> GM[Gmail API]
```

### Project Structure

```text
TASKPULSE/
├── app/
│   ├── __init__.py
│   ├── main.py                  # FastAPI REST API + Bearer Auth + Health Probes
│   ├── dashboard.py             # Streamlit Light-Theme Multi-Page Entrypoint
│   ├── agent_service.py         # Gemini + MCP Stdio Tool-Calling Runner
│   ├── ai_agent.py              # CLI Interactive Gemini + MCP Agent
│   ├── ui_helpers.py            # Shared UI API Client, Metrics & Light Theme CSS
│   ├── assets/                  # Brand Logo, Icon & AI Avatar
│   └── app_pages/               # Dashboard, AI Assistant, Tasks, Calendar, Email Activity, System Status
├── database/
│   ├── __init__.py
│   ├── db.py                    # SQLAlchemy + pg8000 SSL Engine
│   └── time_utils.py            # Asia/Kolkata (IST) Date/Time Parser
├── mcp_server/
│   ├── __init__.py
│   └── task_server.py           # FastMCP Server (9 Tools, 4 Resources, 2 Templates, 5 Prompts)
├── services/
│   ├── __init__.py
│   ├── gemini_client.py         # Shared Gemini Client & Model Config
│   ├── calendar_service.py      # Google Calendar OAuth & CRUD
│   ├── email_templates.py       # Responsive HTML + Plain-Text Email Templates
│   ├── gmail_service.py         # Gmail OAuth, MIME HTML+CID Send & Read Metadata
│   ├── reminder_service.py      # APScheduler Worker, Email Dispatch & Heartbeat
│   └── task_workflow.py         # Shared Task + Integration Orchestrator
├── tests/                       # Consolidated Unit, Integration, API & UI Tests
├── docs/                        # architecture.md, setup.md, deployment.md
├── .streamlit/config.toml       # Light Theme + Soft Lavender & Indigo Palette
├── .env.example
├── .gitignore
├── pyproject.toml
├── requirements.txt
├── requirements-dev.txt
└── README.md
```

---

## MCP Integration & Gemini AI Agent

The FastMCP server (`mcp_server/task_server.py`) communicates over `stdio` and exposes **9 Tools**, **4 Static Resources**, **2 Resource Templates**, **5 Prompts**, and **Progress / Log / Resource Notifications** discovered dynamically by Gemini (`app/agent_service.py`):

| Tool | Purpose |
| --- | --- |
| `create_task` | Creates a task in Supabase, syncs Google Calendar, and schedules a reminder |
| `list_tasks` | Retrieves tasks filtered by status (`all`, `pending`, `in_progress`, `completed`) |
| `update_task` | Updates task fields, updates Calendar, and reschedules reminders on deadline changes |
| `complete_task` | Marks a task completed and cancels pending reminders |
| `delete_task` | Deletes Calendar event, cleans reminders, preserves audit log, deletes task |
| `create_calendar_event` | Creates a standalone Google Calendar event |
| `list_calendar_events` | Lists upcoming Google Calendar events |
| `update_calendar_event` | Updates a standalone Google Calendar event |
| `delete_calendar_event` | Deletes a standalone Google Calendar event |

**MCP Resources & Templates:** `taskpulse://tasks`, `taskpulse://tasks/upcoming`, `taskpulse://calendar/events`, `taskpulse://productivity/summary`, `taskpulse://tasks/{task_id}`, and `taskpulse://calendar/events/{event_id}`.

**MCP Prompts:** `daily_productivity_planning`, `weekly_task_review`, `task_prioritization`, `overdue_task_analysis`, and `meeting_preparation`.

**MCP Sampling, Elicitation & Dual Transports:**
- **Sampling (`request_ai_sampling`):** Server-to-client AI generation via `sampling/createMessage` backed by Gemini with explicit user approval.
- **Elicitation (`elicit_create_task`, `elicit_create_calendar_event`, `elicit_sensitive_action`):** Interactive missing-field collection and sensitive-action confirmation handling `accept`, `decline`, and `cancel`.
- **Streamable HTTP Transport:** Supported alongside `stdio` both via FastAPI (`/mcp`) and standalone (`python -m mcp_server.task_server --transport streamable-http --port 8001`).

Gemini injects current IST date/time context and productivity summaries, reads live MCP resources, looks up real task UUIDs before updates/completions, asks follow-up questions when details are missing, and requires explicit user confirmation before any deletion.

---

## Supabase Database, Google Calendar, Gmail & Reminders

- **Supabase PostgreSQL:** Uses existing `tasks`, `calendar_events`, `reminders`, and `activity_logs` tables with foreign keys, partial/unique indexes, and Row Level Security (RLS) enabled across all tables.
- **Google Calendar:** Uses `token.json` (`calendar.events` scope) with automatic refresh persistence and 404 self-healing during task sync.
- **Gmail Notifications:** Uses `gmail_token.json` (`gmail.send`, `gmail.readonly` scopes) to deliver responsive branded HTML reminder emails (`services/email_templates.py`, inline CID logo + plain-text fallback) and display recent delivery history without exposing secrets.
- **Automated Reminders:** `services/reminder_service.py` checks due reminders every 60 seconds using PostgreSQL advisory locks (`pg_try_advisory_lock`) to prevent duplicate deliveries, records `email_sent` / `email_failed` in `activity_logs`, and writes a live worker heartbeat for dashboard verification.

---

## Dashboard Pages

1. **Dashboard:** Welcome header with IST clock, 5 live KPI cards with 7-day trend sparklines, Task Overview (7D/30D/90D completion & priority analytics), Task Distribution donut, Upcoming Tasks, Scheduled Reminders card, Calendar Sync card, Recent Activity, live System Status bar, and embedded AI Assistant.
2. **AI Assistant:** Conversational workspace with MCP Prompt launcher, live MCP Resource inspector, tool & notification timeline, and session history.
3. **Tasks:** Search, status/priority filters, sorting, creation form, quick complete, inline edit popover, and confirmed delete.
4. **Calendar:** Sync status, linked task indicators, upcoming Google Calendar events, and standalone event CRUD.
5. **Email Activity:** Reminder email delivery history (`email_sent` / `email_failed`), scheduled reminders queue, and read-only recent Gmail metadata.
6. **System Status:** Real-time verified checks across FastAPI, Supabase, Gemini AI, MCP Server (tools, resources, templates, prompts), Google Calendar, Gmail, Reminder Worker, and Auth status.

*(Capture live screenshots from `http://localhost:8501` after starting the backend and dashboard to showcase your deployment.)*

---

## Installation & Environment Setup

```powershell
# 1. Activate virtual environment
.\venv\Scripts\Activate.ps1

# 2. Install production and test dependencies
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt

# 3. Configure environment variables
Copy-Item .env.example .env
# Edit .env with DATABASE_URL, GEMINI_API_KEY, and TASKPULSE_NOTIFICATION_EMAIL
```

Place your Google Cloud OAuth Desktop `credentials.json` in the project root, and run initial local consent once if `token.json` / `gmail_token.json` are not present:

```powershell
python -m services.calendar_service
python -m services.gmail_service
```

See [docs/setup.md](docs/setup.md) and [docs/deployment.md](docs/deployment.md) for full local and cloud deployment guides.

---

## Running the Project

Open three terminals in the project root:

```powershell
# Terminal 1: FastAPI Backend
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Terminal 2: Streamlit Light-Theme Dashboard
python -m streamlit run app/dashboard.py --server.port 8501

# Terminal 3: Reminder Background Worker
python -m services.reminder_service
```

---

## Testing

Run the automated test suite (uses isolated mocks for external APIs and verifies MCP stdio discovery & Streamlit `AppTest` rendering safely without sending real emails or mutating production records):

```powershell
python -m compileall -q app database mcp_server services tests
python -m pytest -v
```

---

## Security Notes

- Never commit `.env`, `credentials.json`, `token.json`, `gmail_token.json`, or `.streamlit/secrets.toml`.
- Set `TASKPULSE_ENV=production` and a strong `TASKPULSE_API_TOKEN` in deployment environments so all protected API endpoints enforce constant-time Bearer authentication and fail closed if misconfigured.
- Keep Supabase Row Level Security (RLS) enabled on all tables.
- API error responses and dashboard views sanitize internal exceptions and never expose credentials, connection strings, or stack traces.

---

## Future Improvements

- Multi-user authentication via OIDC (`st.login`) paired with per-user `user_id` RLS policies in Supabase.
- Configurable custom reminder offsets per task (e.g., 1h, 6h, 24h) and recurring tasks.
- Containerized `docker-compose.yml` / cloud worker templates with external heartbeat monitoring.
