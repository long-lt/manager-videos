#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 chưa được cài. Hãy cài Python 3.11+ trước."
  exit 1
fi

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
python -m pip install -r requirements.txt

HOST="127.0.0.1"
PORT="8765"
URL="http://${HOST}:${PORT}"

# Mở dashboard trên macOS khi server đã khởi động.
( sleep 2; open "$URL" >/dev/null 2>&1 || true ) &
python -m uvicorn app.main:app --host "$HOST" --port "$PORT" --log-level info
