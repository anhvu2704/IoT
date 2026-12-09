#!/usr/bin/env bash
# Model đăng ký khuôn mặt (SFace) cho backend DriverHub, cổng 127.0.0.1:8000.
set -e
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { python3 -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt; }
exec .venv/bin/python face_service.py "$@"
