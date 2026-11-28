# TASKPULSE Deployment Guide

## Production Architecture Requirements

TASKPULSE consists of three separate runtime processes:

1. **FastAPI Backend (`app.main:app`)** — Serves REST APIs, spawns MCP stdio subprocesses per `/chat` request, and handles Supabase + Google Calendar reads/writes.
2. **Streamlit Frontend (`app/dashboard.py`)** — Serves the light-theme productivity dashboard over HTTP/WebSockets and communicates with FastAPI via `TASKPULSE_API_URL`.
3. **Reminder Worker (`services.reminder_service`)** — Persistent background worker (APScheduler polling every 60s) that delivers due email reminders via Gmail.

> **Important:** Automated email reminders will **only** run while the reminder worker process is actively running on an always-on host/container. Local laptop/desktop shutdowns pause reminder delivery until the host resumes.

## Required Environment Variables

| Variable | Required in Prod | Description |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Supabase PostgreSQL connection string (`postgresql://...`) |
| `DATABASE_SSL_MODE` | Recommended | Use `verify-full` with `DATABASE_SSL_CA` when CA cert is mounted (minimum `require`) |
| `GEMINI_API_KEY` | Yes | Google Gemini API key |
| `GEMINI_MODEL` | Optional | Defaults to `gemini-3.5-flash-lite` |
| `TASKPULSE_NOTIFICATION_EMAIL` | Yes | Recipient address for reminder emails |
| `TASKPULSE_REMINDER_HOURS` | Optional | Lead time in hours (1–168, default `24`) |
| `TASKPULSE_API_URL` | Yes (Dashboard) | Internal/public base URL of the FastAPI service |
| `TASKPULSE_ENV` | Yes | Set to `production` to enforce fail-closed API authentication |
| `TASKPULSE_API_TOKEN` | Yes (in prod) | Strong random Bearer token protecting all non-health API endpoints |

## Security & Authentication

- When `TASKPULSE_ENV=production`, `app.main` **fails closed** (`503`) if `TASKPULSE_API_TOKEN` is unset.
- Every endpoint except `GET /` and `GET /health` validates `Authorization: Bearer <token>` using constant-time `hmac.compare_digest`.
- Keep `TASKPULSE_API_TOKEN` identical across FastAPI and Streamlit environment/secrets so the dashboard authenticates seamlessly (or users can unlock via the Workspace Access gate).
- Keep Supabase Row Level Security (RLS) enabled on all four tables so PostgREST public keys cannot query data directly.

## OAuth Credentials in Production

Local `InstalledAppFlow.run_local_server()` cannot open a browser on headless cloud servers (Render, Railway, Fly.io, Cloud Run, EC2, etc.).

Before deploying:
1. Authorize Google Calendar and Gmail **once locally** to generate `token.json` and `gmail_token.json` containing valid `refresh_token` entries.
2. Mount `credentials.json`, `token.json`, and `gmail_token.json` securely as runtime secret files (or inject via your platform's secret mount path) in the container working directory.
3. Ensure the OAuth app in Google Cloud Console is set to **Published** (rather than "Testing") if tokens must remain valid beyond 7 days without re-consent.
4. Both `services/calendar_service.py` and `services/gmail_service.py` run with `allow_interactive=False` in server mode and automatically persist refreshed access tokens safely.

## Production Launch Commands

- **Backend API (bind `0.0.0.0` behind reverse proxy TLS):**
  ```bash
  python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
  ```
- **Dashboard UI:**
  ```bash
  python -m streamlit run app/dashboard.py --server.headless=true --server.address=0.0.0.0 --server.port=8501
  ```
- **Reminder Worker (Persistent Background Service):**
  ```bash
  python -m services.reminder_service
  ```

## Health Check & Platform Verification

- Readiness endpoint: `GET /health` returns HTTP `200` with `{"database": "Connected", "status": "Healthy"}` or HTTP `503` if PostgreSQL is unreachable.
- Full diagnostics (authenticated): `GET /api/status` checks FastAPI, Supabase, Gemini, MCP Server, Google Calendar, Gmail, and Reminder Worker heartbeat.
- Note on multi-host worker heartbeat: `check_reminder_worker_status()` inspects the local heartbeat file (`.taskpulse_worker_heartbeat.json`). If FastAPI and the Reminder Worker run in separate containers without a shared volume, the Reminder Worker tile reports `Stopped` locally unless a shared volume path is configured via `TASKPULSE_HEARTBEAT_FILE`.
