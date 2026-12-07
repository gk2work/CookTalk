#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
runner=uv
if ! command -v "$runner" >/dev/null && [[ -x .venv/bin/uv ]]; then runner=.venv/bin/uv; fi
port="${CHEFTALK_PORT:-8000}"
url="http://127.0.0.1:$port"
health="$(curl --noproxy '*' --fail --silent --max-time 1 -- "$url/api/health" || true)"
case "$health" in
  '{"status":"ready","mode":"local","demo":true}'|'{"status":"ready","mode":"local","demo":false}'|\
  '{"status":"ready","mode":"fake","demo":true}'|'{"status":"ready","mode":"fake","demo":false}')
    demo=false
    if [[ "${CHEFTALK_DEMO:-}" == 1 ]]; then demo=true; fi
    if [[ "$health" == "{\"status\":\"ready\",\"mode\":\"${CHEFTALK_MODE:-local}\",\"demo\":$demo}" ]]; then
      printf 'ChefTalk is already running at %s\n' "$url"
      exit 0
    fi
    printf 'ChefTalk is running at %s with different mode settings. Stop it before changing modes.\n' "$url" >&2
    exit 1
    ;;
esac
exec "$runner" run --locked --offline uvicorn cheftalk.app:app --app-dir backend --host 127.0.0.1 \
  --port "$port" --ws websockets --ws-max-size 4120 --ws-max-queue 8 \
  --no-access-log
