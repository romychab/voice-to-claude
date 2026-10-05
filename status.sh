#!/usr/bin/env bash
# Shows whether voice-to-claude is running and runs a live test through the real claude.
# --samples sends every file in samples/ instead of just the first one.
set -euo pipefail
VTC_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$VTC_REPO/lib/common.sh"

samples=0
for arg in "$@"; do
  case "$arg" in
    --samples) samples=1 ;;
    -h|--help) echo "usage: $0 [--samples]"; exit 0 ;;
    *) vtc_die "unknown option: $arg (usage: $0 [--samples])" ;;
  esac
done

os="$(vtc_os)"
vtc_load_config
fail=0

echo "== Service"
case "$os" in
  Linux)
    state="$("$SYSTEMCTL" --user is-active "$VTC_UNIT_NAME" 2>/dev/null || true)"
    echo "systemd user service $VTC_UNIT_NAME: ${state:-unknown}"
    [ "$state" = active ] || fail=1
    ;;
  Darwin)
    if "$LAUNCHCTL" print "gui/$(id -u)/$VTC_LABEL" >/dev/null 2>&1; then
      echo "launchd agent $VTC_LABEL: loaded"
    else
      echo "launchd agent $VTC_LABEL: NOT loaded"
      fail=1
    fi
    ;;
esac

echo "== Server"
if ! "$PY" "$VTC_REPO/client.py" ping; then
  fail=1
  echo "The server is not running, so Handy pastes your raw Ukrainian text. To start it: run ./install.sh"
fi

echo "== Recent problems (log: $VTC_LOG_FILE)"
if [ -f "$VTC_LOG_FILE" ]; then
  grep -E '"level": "(warning|error)"' "$VTC_LOG_FILE" | tail -n 10 || echo "(none)"
else
  echo "(no log yet)"
fi

if [ "$fail" = 0 ]; then
  echo "== Live test (real claude, uses your subscription)"
  if [ "$samples" = 1 ]; then
    "$PY" "$VTC_REPO/client.py" send "$VTC_REPO"/samples/*.txt || fail=1
  else
    "$PY" "$VTC_REPO/client.py" send "$VTC_REPO/samples/01-rambling-request.txt" || fail=1
  fi
fi

if [ "$fail" = 0 ]; then
  echo "== OK"
else
  echo "== PROBLEMS FOUND: run ./collect-logs.sh and send the file for investigation"
  exit 1
fi
