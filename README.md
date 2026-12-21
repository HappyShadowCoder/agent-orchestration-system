# Agent Orchestration System — Autonomous PR & Code-Review Triage

Multi-agent orchestration system built with **LangGraph**, **OpenAI / Anthropic**, **PostgreSQL**, **ChromaDB**, **Redis + Celery**, **FastAPI**, and **React (Vite + Tailwind CSS)**.

## Architecture

- **Supervisor Agent** (`backend/app/agents/supervisor.py`): Coordinates specialist workers, enforces `MAX_ITERATIONS` and confidence guardrails, stores completed review lessons in ChromaDB episodic memory, and routes critical findings to HITL escalation.
- **Security Agent** (`backend/app/agents/workers.py`): Combines deterministic regex static analysis (`scan_diff_for_secrets_and_vulns`) with structured LLM review. Critical findings trigger `interrupt()`.
- **Performance & Style Agent**: Retrieves repository coding guidelines and past review lessons from ChromaDB before reviewing the diff. Low-risk notes are auto-approved.
- **Test-Runner Agent**: Runs `pytest` in a timeout-bounded subprocess with recursion protection.
- **Human-in-the-Loop (HITL)**: Pauses via LangGraph `interrupt()` and persists durable checkpoints in PostgreSQL (`PostgresSaver`) plus escalation tickets in `escalation_requests`. Resumes via `Command(resume=...)`.
- **Async Execution & Streaming**: FastAPI enqueues jobs to Celery via Redis. Workers append step events to a Redis replay list and publish live updates to Redis Pub/Sub for SSE streaming to React.

## Service Ports

| Service | Host Port | Purpose |
| --- | --- | --- |
| PostgreSQL (`aos_postgres`) | `5434` | LangGraph checkpoints + app tables |
| Redis (`aos_redis`) | `6380` | Celery broker + Pub/Sub event bus |
| ChromaDB (`aos_chromadb`) | `8001` | Vector store (`coding_guidelines`, `episodic_memory`) |
| FastAPI | `8000` | REST + SSE gateway |
| React (Vite) | `5173` | PR Triage Console, Escalation Inbox, Memory Explorer |

## Running Locally

### One-Command Start (Recommended)
```zsh
./start.sh
```
This starts Docker (`postgres`, `redis`, `chromadb`), initializes DB tables, and runs **Celery**, **FastAPI**, and **Vite** together in one terminal with color-coded logs (`[celery]`, `[api]`, `[ui]`). Press **`Ctrl+C`** once to stop all three.

Open http://localhost:5173 (API docs: http://localhost:8000/docs). You can add or test API tokens and switch AI models anytime from the **Settings** button in the top-right corner.

### Manual Start (Optional, 3 Terminals)

1. **Start infrastructure:**
   ```zsh
   docker compose up -d
   ```

2. **Backend setup (already done if `.venv` exists):**
   ```zsh
   source .venv/bin/activate
   cp .env.example .env   # set OPENAI_API_KEY (and optional ANTHROPIC_API_KEY)
   pip install -e ".[dev]"
   ```

3. **Start Celery worker (Terminal 1):**
   ```zsh
   source .venv/bin/activate
   celery -A app.worker.celery_app worker --loglevel=info --pool=solo
   ```

4. **Start FastAPI server (Terminal 2):**
   ```zsh
   source .venv/bin/activate
   uvicorn app.main:app --reload --port 8000
   ```

5. **Start React frontend (Terminal 3):**
   ```zsh
   cd frontend
   npm install
   npm run dev
   ```
   Open http://localhost:5173 in your browser.

## Testing & Evaluation

```zsh
source .venv/bin/activate
pytest backend/tests -v
python backend/evals/run_eval.py
```

## GitHub PR Integration

- **One-click PR URL import (no webhook required):** Switch the UI input toggle to **GitHub PR** and paste any public PR URL (`https://github.com/owner/repo/pull/123`), calling `POST /runs/from-github`.
- **Live webhooks:** Point a GitHub `pull_request` webhook at `POST /webhooks/github` (set `GITHUB_WEBHOOK_SECRET` in `.env` for HMAC-SHA256 signature verification).
- **Posting review comments:** Set `GITHUB_TOKEN` in `.env` (`repo` or `pull_requests:write` scope) and click **Post Review to GitHub** inside any GitHub-linked run (`POST /runs/{thread_id}/post-github-comment`).
