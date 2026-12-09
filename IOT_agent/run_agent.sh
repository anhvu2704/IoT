#!/usr/bin/env bash
# Agent DMS: camera -> model trên Pi -> dashboard DriverHub.
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { python3 -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt; }
exec .venv/bin/python agent.py "$@"
