#!/usr/bin/env bash
# Linux GUI 客户端启动脚本
# 前置：sudo apt install python3-tk dbus；pip3 install -r requirements-linux.txt
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$(cd .. && pwd)/shared:$(cd .. && pwd)/server/shared:${PYTHONPATH:-}"
exec python3 client.py "$@"
