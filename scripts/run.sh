#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
runner=uv
if ! command -v "$runner" >/dev/null && [[ -x .venv/bin/uv ]]; then runner=.venv/bin/uv; fi
exec "$runner" run --locked --offline uvicorn cheftalk.app:app --app-dir backend --host 127.0.0.1 \
  --port "${CHEFTALK_PORT:-8000}" --ws websockets --ws-max-size 4120 --ws-max-queue 8 \
  --no-access-log
