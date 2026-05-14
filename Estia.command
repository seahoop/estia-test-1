#!/bin/bash
# Double-click this file on macOS to start Estia and open the dashboard.
set -e
cd "$(dirname "$0")"

echo "=== Estia ==="

# Kill any previous instance on port 8000
lsof -ti tcp:8000 | xargs kill -9 2>/dev/null || true

# Build the latest UI
echo "Building UI..."
cd ui && npm run build --silent && cd ..

# Start the backend (serves UI + API on :8000)
source venv/bin/activate
echo "Starting server on http://localhost:8000 ..."
sleep 0.5 && open "http://localhost:8000" &
uvicorn capture.api.server:app --port 8000
