#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

# Colors for readable single-terminal logs (orange/amber/cyan/muted)
ORANGE="\033[38;5;208m"
AMBER="\033[38;5;214m"
SLATE="\033[38;5;245m"
RESET="\033[0m"

prefix_logs() {
  local label="$1"
  local color="$2"
  while IFS= read -r line; do
    printf "%b[%s]%b %s\n" "$color" "$label" "$RESET" "$line"
  done
}

# Validate prerequisites
if [ ! -d "$ROOT_DIR/.venv" ]; then
  echo "Error: .venv not found. Create it with: python3 -m venv .venv && source .venv/bin/activate && pip install -e '.[dev]'"
  exit 1
fi

if [ ! -f "$ROOT_DIR/.env" ]; then
  echo "No .env found — copying .env.example to .env (add your API keys in Settings UI or .env)."
  cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
fi

if [ ! -d "$ROOT_DIR/frontend/node_modules" ]; then
  echo "Installing frontend dependencies..."
  (cd "$ROOT_DIR/frontend" && npm install)
fi

# 1. Start backing Docker services (Postgres 5434, Redis 6380, ChromaDB 8001)
echo -e "${ORANGE}[aos]${RESET} Starting Docker services (postgres, redis, chromadb)..."
docker compose up -d

# Wait briefly for Postgres to accept connections, then ensure schema exists
echo -e "${ORANGE}[aos]${RESET} Ensuring database tables and LangGraph checkpoints exist..."
for i in {1..15}; do
  if "$ROOT_DIR/.venv/bin/python" -c "from app.db import init_db; init_db()" >/dev/null 2>&1; then
    break
  fi
  if [ "$i" -eq 15 ]; then
    echo "Error: Could not initialize PostgreSQL on port 5434."
    exit 1
  fi
  sleep 1
done

# 2. Clean shutdown handler: Ctrl+C stops Celery, FastAPI, and Vite together (including children)
CLEANING_UP=0
cleanup() {
  if [ "$CLEANING_UP" -eq 1 ]; then
    return
  fi
  CLEANING_UP=1
  trap - INT TERM EXIT
  echo ""
  echo -e "${ORANGE}[aos]${RESET} Shutting down Celery, FastAPI, and Vite..."
  # Send SIGTERM to the entire process group of this script so piped children stop cleanly
  pkill -TERM -P $$ 2>/dev/null || true
  for pid in "${PIDS[@]:-}"; do
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  echo -e "${ORANGE}[aos]${RESET} Stopped. (Docker services left running; use 'docker compose down' to stop them.)"
}
trap cleanup INT TERM EXIT

# Start each service in its own process group so Ctrl+C cleans up uvicorn/celery/vite subtrees
set -m
PIDS=()

# 3. Start Celery worker
( "$ROOT_DIR/.venv/bin/celery" -A app.worker.celery_app worker --loglevel=info --pool=solo 2>&1 | prefix_logs "celery" "$AMBER" ) &
PIDS+=($!)

# 4. Start FastAPI backend
( "$ROOT_DIR/.venv/bin/uvicorn" app.main:app --reload --port 8000 2>&1 | prefix_logs "api" "$ORANGE" ) &
PIDS+=($!)

# 5. Start React (Vite) frontend
( cd "$ROOT_DIR/frontend" && npm run dev 2>&1 | prefix_logs "ui" "$SLATE" ) &
PIDS+=($!)
set +m

echo ""
echo -e "${ORANGE}==========================================================${RESET}"
echo -e "${ORANGE}  AOS Triage is starting in one terminal!${RESET}"
echo -e "  UI:       http://localhost:5173"
echo -e "  API Docs: http://localhost:8000/docs"
echo -e "  Press ${ORANGE}Ctrl+C${RESET} once to stop all services."
echo -e "${ORANGE}==========================================================${RESET}"
echo ""

wait
