#!/usr/bin/env bash
# RAQA servisini ishga tushirish
set -e
cd "$(dirname "$0")"

if [ ! -d "venv" ]; then
  python3 -m venv venv
  venv/bin/pip install --upgrade pip
  venv/bin/pip install -r requirements.txt
fi

if ! venv/bin/python -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  venv/bin/pip install -r requirements.txt
fi

source venv/bin/activate
export LD_LIBRARY_PATH="/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PORT="${PORT:-8001}"

echo "RAQA: http://0.0.0.0:${PORT}"
exec python app.py
