#!/usr/bin/env bash
# Start the positions console (merge + run UI) at http://localhost:8502
# Extra arguments are passed to Streamlit, e.g. --server.headless true
set -e
cd "$(dirname "$0")"
exec uv run streamlit run positions/run_console.py --server.port 8502 "$@"
