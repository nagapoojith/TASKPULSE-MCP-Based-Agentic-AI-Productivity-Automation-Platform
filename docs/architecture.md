# TASKPULSE Architecture

**Tagline:** Stay on track. Never miss a moment.

## System Overview

TASKPULSE is built around a shared service-layer architecture so every task mutation—whether triggered from the Streamlit dashboard, FastAPI REST endpoints, or natural-language Gemini + MCP tool calling—maintains identical Supabase, Google Calendar, and reminder synchronization.

```mermaid
flowchart LR
    U[User / Browser] --> ST[Streamlit UI<br/>app/dashboard.py]
    CLI[CLI User] --> AI[CLI Agent<br/>app/ai_agent.py]
    ST -->|HTTP + Bearer Auth| API[FastAPI Backend<br/>app/main.py]
    API --> AG[Gemini + MCP Agent<br/>app/agent_service.py]
    AG -->|stdio| MCP[FastMCP Server<br/>mcp_server/task_server.py]
    AI -->|stdio| MCP
    API --> WF[Shared Workflow Layer<br/>services/task_workflow.py]
    MCP --> WF
    WF --> DB[(Supabase PostgreSQL)]
    WF --> GC[Google Calendar Service<br/>services/calendar_service.py]
    WF --> REM[Reminder Scheduler<br/>services/reminder_service.py]
    RW[Reminder Worker Process<br/>APScheduler] --> DB
    RW --> GM[Gmail Service<br/>services/gmail_service.py]
```

## Module Responsibilities

| Layer | File(s) | Responsibility |
| --- | --- | --- |
| **API & Auth** | `app/main.py` | REST endpoints, request validation, optional/production Bearer token auth, sanitized error handling, `/api/status` live health probes. |
| **AI Orchestration** | `app/agent_service.py`, `app/ai_agent.py`, `services/gemini_client.py` | Discovers MCP tools dynamically over `stdio`, passes IST context and confirmation rules to Gemini, executes multi-step tool calls. |
| **MCP Tool Server** | `mcp_server/task_server.py` | Exposes 9 FastMCP tools over `stdio` without duplicating synchronization logic. |
| **Shared Workflow** | `services/task_workflow.py` | Ensures atomic task DB updates, duplicate prevention, Google Calendar sync (with 404 self-heal), reminder scheduling/cancellation, and `activity_logs` auditing. |
| **External Integrations** | `services/calendar_service.py`, `services/gmail_service.py`, `services/email_templates.py` | Google OAuth credential refresh persistence, headless non-interactive safety, request timeouts, MIME HTML+CID email branding, and structured error reporting. |
| **Reminder Worker** | `services/reminder_service.py` | APScheduler background polling every 60s, PostgreSQL advisory locking (`pg_try_advisory_lock`) to avoid duplicate sends while keeping valid DB statuses, and process heartbeat tracking. |
| **Database & Time** | `database/db.py`, `database/time_utils.py` | SQLAlchemy + `pg8000` TLS connection management and strict `Asia/Kolkata` (IST) normalization. |
| **Dashboard UI** | `app/dashboard.py`, `app/ui_helpers.py`, `app/app_pages/*.py` | Light-theme Streamlit multi-page application (`st.navigation`, 6 views) with ECharts analytics, embedded AI assistant, and live MCP capabilities inspection. |

## MCP Tools Exposed (`mcp_server/task_server.py`)

1. `create_task` — Create task in Supabase + sync Google Calendar + schedule reminder (emits MCP progress, log, and resource notifications).
2. `list_tasks` — List tasks filtered by status (`all`, `pending`, `in_progress`, `completed`).
3. `update_task` — Update task fields + sync Calendar event + reschedule reminder when deadline changes (emits progress & resource notifications).
4. `complete_task` — Mark task `completed` + cancel pending reminders (emits progress & resource notifications).
5. `delete_task` — Delete linked Calendar event, clean reminders, preserve audit log (`task_id = NULL`), delete task (emits progress & resource notifications).
6. `create_calendar_event` — Create standalone Google Calendar event.
7. `list_calendar_events` — List upcoming Google Calendar events.
8. `update_calendar_event` — Update standalone Google Calendar event.
9. `delete_calendar_event` — Delete standalone Google Calendar event.

## MCP Resources, Resource Templates & Prompts

- **Static Resources:**
  - `taskpulse://tasks` — Live complete task list from Supabase (IST).
  - `taskpulse://tasks/upcoming` — Live active non-completed upcoming tasks and overdue count.
  - `taskpulse://calendar/events` — Upcoming Google Calendar events linked with TASKPULSE tasks.
  - `taskpulse://productivity/summary` — Live completion rate, priority breakdown, overdue/upcoming counts, and reminder stats.
- **Dynamic Resource Templates:**
  - `taskpulse://tasks/{task_id}` — Individual task details, linked Calendar ID, and reminder records.
  - `taskpulse://calendar/events/{event_id}` — Individual Google Calendar event details and linked task metadata.
- **Reusable Prompts (with required arguments):**
  - `daily_productivity_planning(focus_date)`
  - `weekly_task_review(week_label)`
  - `task_prioritization(focus_goal)`
  - `overdue_task_analysis(action_horizon)`
  - `meeting_preparation(meeting_topic)`

## MCP Sampling, Elicitation & Streamable HTTP Transport

- **MCP Sampling (`request_ai_sampling` + `create_sampling_callback`):** Allows the MCP server to issue `sampling/createMessage` requests grounded in live Supabase tasks; the MCP client enforces explicit user approval before delegating generation to Gemini (`services/gemini_client.py`).
- **MCP Elicitation (`elicit_create_task`, `elicit_create_calendar_event`, `elicit_sensitive_action` + `create_elicitation_callback`):** Allows the MCP server to request missing task/calendar fields or explicit confirmation before deletion via primitive Pydantic schemas, handling `accept`, `decline`, and `cancel` actions cleanly.
- **Dual Transports (`stdio` + `streamable-http`):**
  - Default `stdio`: `python -m mcp_server.task_server`
  - Standalone Streamable HTTP: `python -m mcp_server.task_server --transport streamable-http --host 127.0.0.1 --port 8001`
  - FastAPI-mounted Streamable HTTP: `/mcp` exposed alongside REST routes in `app/main.py` (`streamable_http_app()` + `session_manager.run()`).

## Database Schema & Security (`Supabase PostgreSQL`)

- **`tasks`**: `id` (UUID PK), `title`, `description`, `due_at` (`timestamptz`), `priority` (`low` / `medium` / `high`), `status` (`pending` / `in_progress` / `completed`), `created_at`, `updated_at`.
- **`calendar_events`**: `id` (UUID PK), `task_id` (unique FK -> `tasks.id` ON DELETE CASCADE), `google_event_id`, `event_status`, `created_at`.
- **`reminders`**: `id` (UUID PK), `task_id` (FK -> `tasks.id` ON DELETE CASCADE), `reminder_time` (`timestamptz`), `sent_status` (`pending` / `sent` / `failed` / `cancelled`), `sent_at`, `created_at`, unique `(task_id, reminder_time)`.
- **`activity_logs`**: `id` (UUID PK), `task_id` (nullable FK -> `tasks.id` ON DELETE SET NULL), `action`, `details` (`jsonb`), `created_at`.

Row Level Security (RLS) is enabled across all four tables with zero permissive public/anon policies, blocking direct PostgREST access while allowing authenticated backend server connections.
