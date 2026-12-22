<div align="center">
  <img src="docs/hero-banner.svg" alt="AOS Triage — Multi-Agent PR Orchestration System" width="100%" />

  <br /><br />

  <p>
    <img src="https://img.shields.io/badge/Python-3.11%2B-F97316?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11+" />
    <img src="https://img.shields.io/badge/LangGraph-Multi--Agent-141417?style=for-the-badge&labelColor=0C0C0E&color=F97316" alt="LangGraph" />
    <img src="https://img.shields.io/badge/FastAPI-REST_%2B_SSE-0C0C0E?style=for-the-badge&logo=fastapi&logoColor=F97316" alt="FastAPI" />
    <img src="https://img.shields.io/badge/Celery_%2B_Redis-Async_Queue-0C0C0E?style=for-the-badge&logo=redis&logoColor=F97316" alt="Celery + Redis" />
    <img src="https://img.shields.io/badge/PostgreSQL-Checkpoints-0C0C0E?style=for-the-badge&logo=postgresql&logoColor=F97316" alt="PostgreSQL" />
    <img src="https://img.shields.io/badge/ChromaDB-Vector_RAG-0C0C0E?style=for-the-badge&color=F97316" alt="ChromaDB" />
    <img src="https://img.shields.io/badge/React_19-Vite_%2B_Tailwind_v4-0C0C0E?style=for-the-badge&logo=react&logoColor=F97316" alt="React 19" />
  </p>

  <p>
    <img src="https://img.shields.io/badge/pytest-32_passing-22C55E?style=flat-square" alt="32 tests passing" />
    <img src="https://img.shields.io/badge/blind_PR_recall-100%25_(12%2F12)-F97316?style=flat-square" alt="100% blind recall" />
    <img src="https://img.shields.io/badge/tokens_at_rest-Fernet_Encrypted-F59E0B?style=flat-square" alt="Fernet encrypted" />
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-52525B?style=flat-square" alt="MIT License" /></a>
    <a href="https://github.com/HappyShadowCoder/agent-orchestration-system/stargazers"><img src="https://img.shields.io/github/stars/HappyShadowCoder/agent-orchestration-system?style=flat-square&color=F97316" alt="GitHub stars" /></a>
    <a href="https://github.com/HappyShadowCoder/agent-orchestration-system/issues"><img src="https://img.shields.io/github/issues/HappyShadowCoder/agent-orchestration-system?style=flat-square&color=F59E0B" alt="GitHub issues" /></a>
  </p>

  <p>
    <a href="#architecture">Architecture</a> ·
    <a href="#quickstart">Quickstart</a> ·
    <a href="#blind-benchmark-results">Benchmarks</a> ·
    <a href="#github-pr-integration">GitHub Integration</a> ·
    <a href="#security-hardening">Security</a> ·
    <a href="#api-reference">API</a>
  </p>
</div>

---

**AOS Triage** is a production-style **multi-agent PR & code-review orchestration system** built with **LangGraph**, **OpenAI / Anthropic**, **PostgreSQL**, **ChromaDB**, **Redis + Celery**, **FastAPI**, and **React**.

Instead of a single-prompt LLM demo, it coordinates specialized agents under a **Supervisor**, persists durable graph checkpoints for **human-in-the-loop (`interrupt()`) escalation**, learns from **false-positive feedback** in ChromaDB, posts **inline GitHub PR reviews with ```` ```suggestion ```` fix blocks**, and streams every step live over **Server-Sent Events (SSE)**.

## Key Features

| Capability | What It Does |
| --- | --- |
| **Supervisor Delegation** | LangGraph cyclic state machine routing between `Security`, `Performance & Style`, `Test-Runner`, and `HITL Gate` with configurable `MAX_ITERATIONS` and confidence thresholds. |
| **CodeRabbit-Style Walkthrough** | AI-generated plain-English summary with **Review Effort (`1–5`)**, **Merge Risk (`minimal → critical`)**, **What Changed**, **Key Risks**, **Changed Files** table, and auto-rendered **Mermaid Sequence Diagrams**. |
| **`.aos.yml` Repo Config** | Supports `profile` (`chill` / `assertive`), glob `path_filters` (skips lockfiles/`dist`), `path_instructions` (folder-specific rules), and `sequence_diagrams` toggle—auto-loaded from GitHub repos (`.aos.yml` or `.coderabbit.yaml`). |
| **Interactive PR Chat** | Ask follow-up questions inside any run view grounded in the diff, findings, and ChromaDB guidelines—with a one-click toggle to save team preferences back to Memory. |
| **Multi-Layer Security Scanner** | Combines regex + **Python `ast`** + multi-line SQLi deterministic checks (hardcoded secrets, single/multi-line SQLi via f-string/`%`/`.format`, `yaml.load()`, path traversal, timing attacks, token logging, mutable defaults) with **evidence-grounded** LLM analysis (IDOR, SSRF, missing webhook HMAC), non-colliding `AI-SEC-XX` IDs, and automatic deduplication. |
| **Hallucination-Guarded Style & Perf Review** | Checks diff against ChromaDB guidelines and semantic/inverted-logic bugs; discards any LLM finding whose `snippet` isn't verbatim in the diff or falsely claims missing type annotations, deduplicates repeats, and anchors every note to its exact line number. |
| **ChromaDB Memory & Feedback Loop** | Retrieves repository coding guidelines + past lessons via vector search. Clicking **Not an Issue** on any finding saves a corrective memory so future reviews stop repeating false positives. |
| **Durable HITL Escalation** | Critical findings pause execution via LangGraph `interrupt()`, persisting state in PostgreSQL (`PostgresSaver`). Approve or override from the inline banner or **Escalations** inbox to resume with `Command(resume=...)`. |
| **Inline GitHub PR Reviews** | Import any public/private PR URL or wire `/webhooks/github`, then publish line-by-line review comments with one-click ```` ```suggestion ```` patches directly onto GitHub. |
| **Multi-File Diff Viewer** | Collapsible per-file diff sections with file filter pills, old/new line-number gutters, inline findings anchored under exact lines, and `Suggested Fix` blocks. |
| **Runtime Settings UI (No `.env` Required)** | Manage API tokens (Fernet-encrypted in Postgres), live-test OpenAI/Anthropic/GitHub keys, pick models with a **Recommended / What to Expect** guide, and monitor green PostgreSQL/Redis/ChromaDB connection status. |

## Architecture

```mermaid
flowchart TD
    UI["React Dashboard (Vite + Tailwind)"] -->|REST + SSE| API["FastAPI Gateway"]
    GH["GitHub Webhooks / PR URL"] -->|HMAC Verified| API
    API -->|Enqueue Job| Redis["Redis (Broker + Pub/Sub + Replay List)"]
    API -->|Runs / Tickets / Encrypted Settings| PG["PostgreSQL (App Tables + PostgresSaver)"]
    Redis --> Celery["Celery Worker"]
    Celery -->|Execute StateGraph| Sup["Supervisor Agent"]

    subgraph Orchestration ["LangGraph Multi-Agent Core"]
        Sup -->|Delegate| Sec["Security Agent (AST + Regex + LLM)"]
        Sup -->|Delegate| Style["Style & Perf Agent (ChromaDB RAG)"]
        Sup -->|Delegate| Test["Test-Runner Agent (Sandboxed pytest)"]
        Sup -->|Critical Risk / Low Confidence| HITL["HITL interrupt() Gate"]
        Sec & Style & Test & HITL --> Sup
    end

    Sec & Style <-->|Tiered Routing + Fallback| LLMs["OpenAI / Anthropic Router"]
    Style & Sec <-->|Guidelines & False Positives| Chroma["ChromaDB (Vector Store)"]
    Sup <-->|Durable Checkpoints| PG
    Celery -->|Live Step Events| Redis
```

## Blind Benchmark Results

Evaluated on **3 realistic, zero-hint multi-file PRs** containing 12 planted bugs (timing attack, IDOR, secret logging, mutable default arg, `time.sleep` in async, `yaml.load()` RCE, `%`-formatted SQLi, path traversal, missing webhook HMAC, N+1 DB query, broad `except`, and missing bounds check) plus a clean refactor control PR:

| Metric | Run 1 (`gpt-4o-mini` + basic) | Run 2 (`gpt-4o-mini` + upgraded) | Run 3 (**`gpt-4o`** + upgraded) |
| --- | :---: | :---: | :---: |
| **Planted Bugs Caught (Recall)** | `5 / 12` (**42%**) | `10 / 12` (**83%**) | **`12 / 12` (100%)** |
| **False Critical Security Alerts** | `1` | `0` | **`0`** |
| **Hallucinated Missing Type Notes** | `1` | `1` | **`0`** |
| **HITL Pause Triggered on Critical PR** | No | Yes | **Yes (`merge_risk: critical`)** |
| **Total Runtime (all 3 PRs)** | `45s` | `39s` | **`31s`** |

Deterministic static evaluation baseline (`python backend/evals/run_eval.py`): **12/12** (`precision: 1.0`, `recall: 1.0`, `f1: 1.0`, `hitl_accuracy: 1.0`).

## Quickstart

### One-Command Start (Recommended)

```zsh
git clone https://github.com/HappyShadowCoder/agent-orchestration-system.git
cd agent-orchestration-system
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
./start.sh
```

`./start.sh` automatically:
1. Starts Docker services (**PostgreSQL** `5434`, **Redis** `6380`, **ChromaDB** `8001`).
2. Initializes relational tables and LangGraph checkpoint tables.
3. Launches **Celery**, **FastAPI**, and **Vite** in one terminal with color-coded logs (`[celery]`, `[api]`, `[ui]`).
4. Cleanly stops all three processes on a single **`Ctrl+C`**.

Then open **http://localhost:5173** → click the **Settings** gear icon (top-right):
1. Paste your **OpenAI API Key** (and optional **Anthropic** / **GitHub Token**).
2. Click **Test Token** to validate live.
3. *(Optional)* Open **AI Models** → click **Apply Recommended** (`gpt-4o` or `claude-sonnet-4-20250514`).
4. Click **Save Settings** — tokens are encrypted at rest and apply immediately with zero restart.

> **No `.env` file required** for local development. Copy `.env.example` to `.env` only if you want to override default ports, CORS origins, or set a custom `AOS_ENCRYPTION_KEY`.

### Service Ports

| Service | Host Port | Purpose |
| --- | :---: | --- |
| **PostgreSQL** (`aos_postgres`) | `5434` | App tables, encrypted `app_settings`, and LangGraph checkpoints |
| **Redis** (`aos_redis`) | `6380` | Celery broker, Pub/Sub stream, and 24h replay list |
| **ChromaDB** (`aos_chromadb`) | `8001` | `coding_guidelines` and `episodic_memory` collections |
| **FastAPI** | `8000` | REST + SSE gateway (`/docs` for Swagger UI) |
| **React (Vite)** | `5173` | PR Triage Console, Escalations Inbox, Memory Explorer |

## GitHub PR Integration

- **Instant PR URL Import:** Click **New PR Review → GitHub PR** and paste any public PR URL (`https://github.com/owner/repo/pull/123`). Works with zero webhook setup.
- **Inline PR Reviews:** Add a `GitHub Token` (`pull_requests:write`) in **Settings**, then click **Post Inline Review to GitHub**. Uses the Pull Request Reviews API with exact RIGHT-side line mapping, ```` ```suggestion ```` blocks, automatic `REQUEST_CHANGES → COMMENT` fallback on your own PRs, and summary fallback if GitHub rejects any inline position.
- **Webhooks:** Point a GitHub `pull_request` webhook (`opened`, `synchronize`, `reopened`) at `POST /webhooks/github` with `GITHUB_WEBHOOK_SECRET` configured in **Settings** or `.env`.

## Security Hardening

- **Fernet Encryption at Rest:** API tokens saved via Settings are encrypted (`enc:v1:`) using `AOS_ENCRYPTION_KEY` or an auto-generated gitignored `.aos_key` (`0600` permissions). Raw tokens are never returned to the browser.
- **Fail-Closed Webhooks:** `POST /webhooks/github` rejects unsigned requests (`401`) unless `ALLOW_UNSIGNED_WEBHOOKS=true` is explicitly enabled.
- **Atomic HITL Resolution:** `POST /escalations/{id}/resolve` uses a conditional SQL `UPDATE ... WHERE id = :id AND status = 'pending'` to prevent double-click races from spawning duplicate resume workers.
- **Subprocess Safety:** `run_sandboxed_pytest` enforces repository-root path containment, recursion guarding (`AOS_TEST_RUNNER_ACTIVE`), 30s timeout, and TTY detachment (`stdin=DEVNULL`, `start_new_session=True`).
- **Configurable CORS:** Allowed origins driven by `CORS_ORIGINS` in `.env` / defaults.

## API Reference

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/health` | Service connectivity (`postgres`, `redis`, `chromadb`), active models, and guardrails |
| `POST` | `/runs` | Submit a pasted diff / snippet and enqueue Celery triage |
| `POST` | `/runs/from-github` | Fetch live diff from a GitHub PR URL and enqueue triage |
| `GET` | `/runs` | List recent PR runs with pending escalation counts |
| `GET` | `/runs/{thread_id}` | Full detail: Walkthrough, findings, dismissed items, audit logs, diff, and events |
| `DELETE` | `/runs/{thread_id}` | Delete run and clean up checkpoints, logs, Redis history, and episodic entry |
| `GET` | `/runs/{thread_id}/stream` | Server-Sent Events (replays Redis history, then streams live Pub/Sub updates) |
| `POST` | `/runs/{thread_id}/generate-overview` | Generate or refresh the AI CodeRabbit-style Walkthrough & Mermaid diagram |
| `GET/POST` | `/runs/{thread_id}/chat` | Interactive PR Q&A grounded in diff, findings, and ChromaDB memory |
| `POST` | `/runs/{thread_id}/post-github-comment` | Post inline GitHub PR review + ```` ```suggestion ```` blocks |
| `POST` | `/runs/{thread_id}/findings/dismiss` | Mark finding as false positive & store correction in ChromaDB |
| `DELETE` | `/runs/{thread_id}/findings/dismiss/{id}` | Undo dismissal & remove ChromaDB lesson |
| `GET` | `/escalations` | List HITL escalation tickets (`?status=pending`) |
| `POST` | `/escalations/{id}/resolve` | Atomically approve/reject and resume LangGraph checkpoint |
| `GET/POST/DELETE` | `/memory/guidelines` | Manage ChromaDB coding guidelines |
| `GET` | `/memory/episodic` · `/memory/search` | Browse and semantically search ChromaDB memory |
| `GET/PUT` | `/settings` | Read masked config & persist encrypted tokens, models, and guardrails |
| `POST` | `/settings/test` | Live-test OpenAI, Anthropic, or GitHub API tokens |
| `POST` | `/webhooks/github` | HMAC-SHA256 verified GitHub `pull_request` webhook receiver |

## Testing & Evaluation

```zsh
source .venv/bin/activate
pytest backend/tests -v
python backend/evals/run_eval.py
```

```zsh
cd frontend
npm run build
```

## Project Structure

```text
agent-orchestration-system/
├── start.sh                      # One-command launcher (Docker + Celery + FastAPI + Vite)
├── docker-compose.yml            # PostgreSQL 16, Redis 7, ChromaDB
├── pyproject.toml                # Python dependencies & packaging
├── docs/hero-banner.svg          # Animated README banner
├── backend/
│   ├── app/
│   │   ├── main.py               # FastAPI routes & SSE streaming
│   │   ├── config.py             # Pydantic settings defaults
│   │   ├── security.py           # Fernet encryption at rest
│   │   ├── runtime_settings.py   # DB overrides, token tests, model metadata guide
│   │   ├── github.py             # Diff line parser, inline review poster, webhook HMAC
│   │   ├── repo_config.py        # Safe .aos.yml / .coderabbit.yaml parser & path filters
│   │   ├── db/                   # SQLAlchemy models, PostgresSaver, ChromaDB client
│   │   ├── llm/router.py         # OpenAI / Anthropic factory with fallback
│   │   ├── agents/               # State, Supervisor, Walkthrough, grounded Workers, AST/regex tools
│   │   └── worker/               # Celery app, tasks, Redis Pub/Sub & replay list
│   ├── evals/                    # Deterministic security & HITL eval benchmark
│   └── tests/                    # 32 unit & integration tests
└── frontend/
    └── src/                      # React 19 + Vite + Tailwind v4 dark/orange dashboard
```

## License

Released under the [MIT License](LICENSE).
