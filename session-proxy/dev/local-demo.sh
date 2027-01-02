#!/usr/bin/env bash
# Try the session proxy on this computer: a mock device, a stand-in for ACEX and the proxy in local mode.
#
#   ./session-proxy/dev/local-demo.sh
#
# Then, in another terminal:
#
#   ssh -p 18022 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null demo@127.0.0.1
#
# The user name `demo` is the session id. The lines you type show up in the output of this script. The session can be
# taken once; stop this script (Ctrl-C) and start it again for the next one. Everything it starts is stopped with it.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python="$here/.venv/bin/python"
work="$(mktemp -d)"
pids=()

if [ ! -x "$python" ]; then
  echo "Run 'poetry install' in $here first." >&2
  exit 1
fi

cleanup() {
  for pid in "${pids[@]:-}"; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
  done
  rm -rf "$work"
}
trap cleanup EXIT INT TERM

(cd "$here/../mock-device" && exec env SSH_PORT=2222 MOCK_BIND=127.0.0.1 SSH_USERNAME=admin SSH_PASSWORD=admin \
  MOCK_HOST_KEY="$work/device_key" "$python" server.py >"$work/device.log" 2>&1) &
pids+=($!)

"$python" -u "$here/dev/fake_api.py" --port 18080 --session-id demo --device 127.0.0.1:2222 &
pids+=($!)

"$here/.venv/bin/acex-session-proxy" host-key --file "$work/host_key" >/dev/null 2>&1

ACEX_BASE_URL=http://127.0.0.1:18080 \
ACEX_SESSION_PROXY_MODE=local \
ACEX_SESSION_PROXY_FRONT_HOST=127.0.0.1 \
ACEX_SESSION_PROXY_FRONT_PORT=18022 \
ACEX_SESSION_PROXY_HOST_KEY_FILE="$work/host_key" \
  "$here/.venv/bin/acex-session-proxy" &
pids+=($!)

wait
