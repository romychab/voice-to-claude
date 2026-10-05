#!/usr/bin/env bash
# Installs voice-to-claude as a per-user background service (no root needed).
# Safe to run again, e.g. after `git pull` or after moving this folder.
set -euo pipefail
VTC_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$VTC_REPO/lib/common.sh"

install_linux() {
  local unit
  unit="$(vtc_unit_path)"
  mkdir -p "$(dirname "$unit")"
  vtc_render_systemd_unit > "$unit"
  echo "Wrote $unit"
  "$SYSTEMCTL" --user daemon-reload
  "$SYSTEMCTL" --user enable "$VTC_UNIT_NAME" >/dev/null 2>&1
  "$SYSTEMCTL" --user restart "$VTC_UNIT_NAME"
}

install_macos() {
  local plist domain i
  plist="$(vtc_plist_path)"
  domain="gui/$(id -u)"
  mkdir -p "$(dirname "$plist")"
  vtc_render_launchd_plist > "$plist"
  echo "Wrote $plist"
  "$LAUNCHCTL" bootout "$domain/$VTC_LABEL" >/dev/null 2>&1 || true
  for i in 1 2 3 4 5; do
    # Right after bootout, bootstrap can briefly fail with "Input/output error"; retry.
    if "$LAUNCHCTL" bootstrap "$domain" "$plist" 2>/dev/null; then
      break
    fi
    [ "$i" = 5 ] && vtc_die "launchctl bootstrap failed. Try: launchctl bootstrap $domain \"$plist\""
    sleep 1
  done
  "$LAUNCHCTL" kickstart -k "$domain/$VTC_LABEL"
}

main() {
  local os
  os="$(vtc_os)"
  vtc_load_config

  echo "== Checking prerequisites"
  echo "python3: $PY"
  [ -x "$VTC_CLAUDE_BIN" ] \
    || vtc_die "claude not found (looked for: $VTC_CLAUDE_BIN). Install Claude Code and make sure 'claude' is on your PATH."
  echo "claude:  $VTC_CLAUDE_BIN"
  echo "Asking claude a tiny question to confirm it is logged in..."
  "$PY" "$VTC_REPO/client.py" check-claude \
    || vtc_die "claude did not answer. Run 'claude' once, log in with your subscription, then re-run ./install.sh"

  mkdir -p "$VTC_STATE_DIR" "$VTC_WORKDIR" "$VTC_LOG_DIR"
  vtc_write_install_env
  VTC_SERVICE_PATH="$(vtc_service_path)"

  echo "== Installing the service"
  case "$os" in
    Linux) install_linux ;;
    Darwin) install_macos ;;
  esac

  echo "== Waiting for the server"
  vtc_wait_for_server \
    || vtc_die "the server did not start. Run ./collect-logs.sh and send the file for investigation."
  "$VTC_REPO/status.sh"
}

main "$@"
