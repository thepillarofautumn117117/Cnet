#!/usr/bin/env bash
# Start the campus SDN controller (OpenFlow on :6653, dashboard on :8080).
# Extra arguments are passed through, e.g.  ./run_controller.sh --campus-policy baseline
ROOT="$(cd "$(dirname "$0")" && pwd)"
exec "$ROOT/.venv/bin/python" "$ROOT/controller/run.py" "$@"
