<div align="center">
  <img src="docs/hero-banner.svg" alt="DiffGate — Multi-Agent PR Triage & Review Gate" width="100%" />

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
    <img src="https://img.shields.io/badge/pytest-40_passing-22C55E?style=flat-square" alt="40 tests passing" />
    <img src="https://img.shields.io/badge/architecture-Parallel_Fan--Out-F97316?style=flat-square" alt="Parallel Fan-Out" />
    <img src="https://img.shields.io/badge/tokens_at_rest-Fernet_Encrypted-F59E0B?style=flat-square" alt="Fernet encrypted" />
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-52525B?style=flat-square" alt="MIT License" /></a>
    <a href="https://github.com/HappyShadowCoder/agent-orchestration-system/stargazers"><img src="https://img.shields.io/github/stars/HappyShadowCoder/agent-orchestration-system?style=flat-square&color=F97316" alt="GitHub stars" /></a>
    <a href="https://github.com/HappyShadowCoder/agent-orchestration-system/issues"><img src="https://img.shields.io/github/issues/HappyShadowCoder/agent-orchestration-system?style=flat-square&color=F59E0B" alt="GitHub issues" /></a>
  </p>

  <p>
    <a href="#architecture">Architecture</a> ·
    <a href="#quickstart">Quickstart</a> ·
    <a href="#evaluation--limitations">Evaluation</a> ·
    <a href="#github-pr-integration">GitHub Integration</a> ·
    <a href="#security-hardening">Security</a> ·
    <a href="#api-reference">API</a>
  </p>
</div>

---

**DiffGate** *(formerly AOS Triage)* is a **multi-agent PR triage & review gate** built with **LangGraph**, **OpenAI / Anthropic**, **PostgreSQL**, **ChromaDB**, **Redis + Celery**, **FastAPI**, and **React**.

Instead of a single-prompt LLM demo, it coordinates specialized agents under a **Supervisor**, persists durable graph checkpoints for **human-in-the-loop (`interrupt()`) escalation**, learns from **false-positive feedback** in ChromaDB, posts **inline GitHub PR reviews with ```` ```suggestion ```` fix blocks**, and streams every step live over **Server-Sent Events (SSE)**.

## Key Features

| Capability | What It Does |
| --- | --- |
| **Parallel Fan-Out Orchestration** | LangGraph fetches repository context once, then runs `Security`, `Performance & Style`, and `Test-Runner` **concurrently in one superstep**, handing off to a deterministic coordinator for the **HITL Gate**, Walkthrough, and memory storage. |
| **Repository Context** | AST-guided collector (`repo_context.py`) loads **full changed Python files**, **callers** elsewhere in the repo, and **referenced helper definitions**—so reviewers can verify whether ownership, auth, or validation already happens outside the diff hunk. |
| **One-Click GitHub Action** | Reusable composite Action (`action.yml` + standalone `cli_review.py`) reviews PRs automatically and posts inline ```` ```suggestion ```` comments with **zero dashboard, Postgres, Redis, or Celery required**. |
| **Per-File Diff Chunking** | Splits large multi-file PRs along `diff --git` boundaries and explicitly reports any `omitted_chars` past the 8-chunk LLM cap instead of silently truncating. |
| **Isolated Target-Repo Test Runner** | Shallow-clones the PR head and executes its `pytest` suite inside an ephemeral **non-root (`65534:65534`), `--cap-drop ALL`, `no-new-privileges`, `--network none`, read-only** Docker container (`Dockerfile.sandbox` → `AOS_SANDBOX_IMAGE`) with `docker kill` on timeout. Verified locally against a synthetic 4-test repo (caught non-root UID, blocked network & `/repo` writes, and reported deliberate failure); arbitrary repo dependencies still require a pre-built image. Paste-a-diff runs honestly skip tests. |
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
    UI["React Dashboard (Vite + Tailwind)"] -->|REST + SSE| API["FastAPI Gateway (opt-in AOS_API_KEY)"]
    GH["GitHub Webhooks / PR URL"] -->|HMAC Verified| API
    API -->|Enqueue Job| Redis["Redis (Broker + Pub/Sub + Replay List)"]
    API -->|Runs / Tickets / Encrypted Settings| PG["PostgreSQL (App Tables + PostgresSaver)"]
    Redis --> Celery["Celery Worker"]
    Celery -->|Execute StateGraph| FanOut["Parallel Fan-Out"]

    subgraph Orchestration ["LangGraph Multi-Agent Core"]
        FanOut --> Sec["Security Agent (AST + Regex + Chunked LLM)"]
        FanOut --> Style["Style & Perf Agent (ChromaDB RAG + Chunked LLM)"]
        FanOut --> Test["Test-Runner Agent (Isolated Docker pytest)"]
        Sec & Style & Test --> Coord["Deterministic Coordinator"]
        Coord -->|Critical Risk| HITL["HITL interrupt() Gate"]
        HITL -->|Command resume| Coord
    end

    Sec & Style <-->|Tiered Routing + Fallback| LLMs["OpenAI / Anthropic Router"]
    Style & Sec <-->|Guidelines & False Positives| Chroma["ChromaDB (Vector Store)"]
    Coord <-->|Durable Checkpoints| PG
    Celery -->|Live Step Events| Redis
```

## Live Demo (Isolated Docker Sandbox)

A real run against a temporary stdlib-only PR (`Qurating-Reimplementation#4`) with `AOS_API_KEY` enabled and `AOS_SANDBOX_IMAGE=aos-sandbox:local`: the dashboard unlocked via `Authorization: Bearer` + `fetch` SSE, ran the three parallel workers (`Trace (6)`), reported `Security: 0`, and caught the deliberate `pytest` assertion failure inside the non-root, `--network none`, read-only container.

<p align="center">
  <img src="docs/sandbox-failing-test-demo.jpg" alt="DiffGate catching a failing pytest test inside the isolated Docker sandbox" width="100%" />
</p>

> *Note:* This screenshot was captured right before commit `f148c9f` / `efcbe81`, which updated the Walkthrough coordinator to automatically force `Action Required` / `High` merge risk whenever target tests fail or time out.

## Evaluation & Limitations

- **Deterministic smoke suite** (`python backend/evals/run_eval.py`): tests basic static rules (`12/12` sanity check). Because this tiny suite closely mirrors the static scanner rules, it is **not** a measure of real-world recall.
- **Baseline comparison harness** (`python backend/evals/compare_baselines.py --dataset backend/evals/held_out_10.jsonl`): compares `single_llm`, `static_plus_llm`, and `multi_agent`. Tested on **10 small synthetic cases** (raw output in `backend/evals/results_held_out_10.json`) — **too few to draw a conclusion**; run it on 30–50 real unseen PRs before claiming whether multi-agent beats a single LLM call.
- **Known limitations:**
  - `Dockerfile.sandbox` pre-installs `pytest`, **not** arbitrary repos' `requirements.txt` packages—build a repo-specific image and set `AOS_SANDBOX_IMAGE` to run complex repos offline.
  - Diff chunking caps at 8 chunks × 5,500 chars per run to control LLM token cost; omitted characters are visibly reported in summaries/audit logs (and Walkthrough truncates at 16,000 chars with a visible note).
  - Set `AOS_API_KEY` before exposing FastAPI beyond localhost. The React dashboard sends `Authorization: Bearer <key>` on API calls and uses `fetch` + `ReadableStream` for SSE (prompting once via a `sessionStorage` unlock modal on `401`).
  - Integration tests require PostgreSQL running (`docker compose up -d`).

## One-Click GitHub Action (No Dashboard Required)

Drop `.github/workflows/diffgate.yml` into any Python repository (template at [`.github/workflows/diffgate-review.example.yml`](.github/workflows/diffgate-review.example.yml)):

```yaml
name: DiffGate PR Review

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  pull-requests: write

jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 1
      - uses: HappyShadowCoder/agent-orchestration-system@main
        with:
          openai-api-key: ${{ secrets.OPENAI_API_KEY }}
          model: gpt-4o
          github-token: ${{ secrets.GITHUB_TOKEN }}
```

The Action runs `backend/app/cli_review.py` directly against `$GITHUB_WORKSPACE` (giving the reviewer full changed files, callers, and helper definitions) and posts inline PR comments + ```` ```suggestion ```` blocks automatically—no database, queue, or dashboard server needed.

## Quickstart (Full Dashboard + HITL)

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
- **Optional API Auth (`AOS_API_KEY`):** When set, all non-public endpoints require a constant-time `Authorization: Bearer <key>` or `X-API-Key: <key>` header (`/health` and HMAC-verified `/webhooks/github` remain accessible). The React UI supports it across REST and `fetch`-based SSE streams without putting secrets in URL query strings.
- **Subprocess & Container Safety:** External PR tests run inside an ephemeral `--user 65534:65534`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--network none`, `--read-only`, memory/CPU/PID-capped Docker container without mounting tokens or the Docker socket, and force-kill the container (`docker kill`) on timeout. Local self-checks enforce repo-root path containment, recursion guarding, 30s timeout, and TTY detachment.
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
├── docs/
│   ├── logo.svg                  # DiffGate geometric mark (also served as favicon)
│   ├── hero-banner.svg           # Animated README banner
│   └── sandbox-failing-test-demo.jpg
├── backend/
│   ├── app/
│   │   ├── main.py               # FastAPI routes & SSE streaming
│   │   ├── config.py             # Pydantic settings defaults
│   │   ├── security.py           # Fernet encryption at rest
│   │   ├── runtime_settings.py   # DB overrides, token tests, model metadata guide
│   │   ├── github.py             # Diff line parser, inline review poster, webhook HMAC
│   │   ├── repo_config.py        # Safe .aos.yml / .coderabbit.yaml parser & path filters
│   │   ├── repo_context.py       # AST full-file, caller & helper-definition collector
│   │   ├── cli_review.py         # Standalone zero-DB runner for GitHub Actions
│   │   ├── sandbox.py            # Isolated --network none Docker target-PR test runner
│   │   ├── db/                   # SQLAlchemy models, PostgresSaver, ChromaDB client
│   │   ├── llm/router.py         # OpenAI / Anthropic factory with fallback
│   │   ├── agents/               # State, parallel fan-out graph, coordinator, chunked grounded workers
│   │   └── worker/               # Celery app, tasks, Redis Pub/Sub & replay list
│   ├── evals/                    # Static sanity suite + held-out single-LLM vs multi-agent harness
│   └── tests/                    # 40 unit & integration tests (DB tests require Postgres)
├── action.yml                    # Reusable composite GitHub Action
├── .github/workflows/            # Copy-paste PR review workflow template
└── frontend/
    └── src/                      # React 19 + Vite + Tailwind v4 dark/orange dashboard
```

## License

Released under the [MIT License](LICENSE).
