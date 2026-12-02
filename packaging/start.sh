#!/bin/sh
# Fallback chain: python3 -> python -> node (HTTPS)
cd "$(dirname "$0")" || exit 1

if command -v python3 >/dev/null 2>&1; then
    echo "[INFO] Using python3 (HTTPS mode)."
    exec python3 serve.py "$@"
fi

if command -v python >/dev/null 2>&1; then
    echo "[INFO] Using python (HTTPS mode)."
    exec python serve.py "$@"
fi

if command -v node >/dev/null 2>&1; then
    echo "[INFO] Python not found, using Node.js (HTTPS mode)."
    exec node serve.js "$@"
fi

echo "[ERROR] Neither python3 nor node found."
echo "  Linux: sudo apt install python3"
exit 1
