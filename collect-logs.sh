#!/usr/bin/env bash
# Writes one diagnostics file to send for investigation.
# It contains what you dictated (server.log at debug level): review it before sending.
# --all includes every rotated log file instead of the last 500 lines.
set -uo pipefail  # no -e: collect as much as possible even when parts fail
VTC_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$VTC_REPO/lib/common.sh"

all=0
for arg in "$@"; do
  case "$arg" in
    --all) all=1 ;;
    -h|--help) echo "usage: $0 [--all]"; exit 0 ;;
    *) vtc_die "unknown option: $arg (usage: $0 [--all])" ;;
  esac
done

os="$(vtc_os)"
vtc_load_config
out="$PWD/voice-to-claude-diagnostics-$(date +%Y%m%d-%H%M%S).txt"

section() { printf '\n===== %s =====\n' "$1"; }
run() {
  echo "\$ $*"
  "$@" 2>&1
  echo "(exit code $?)"
}
show_file() {
  if [ -f "$1" ]; then
    echo "--- $1"
    cat "$1"
  else
    echo "--- $1 (missing)"
  fi
}

{
  echo "voice-to-claude diagnostics, generated $(date)"
  echo "WARNING: this file contains text you dictated (from server.log). Review it before sending."

  section "repo"
  run git -C "$VTC_REPO" log -1 --format='%h %ci %s'
  run git -C "$VTC_REPO" status --short

  section "system"
  run uname -a
  if [ "$os" = Darwin ]; then
    run sw_vers
  else
    show_file /etc/os-release
    echo "XDG_SESSION_TYPE=${XDG_SESSION_TYPE:-} XDG_CURRENT_DESKTOP=${XDG_CURRENT_DESKTOP:-}"
  fi

  section "tools"
  run "$PY" --version
  run "$PY" -c 'import anthropic; print("anthropic", anthropic.__version__)'
  echo "environment ok: $VTC_VENV_OK"
  # Only whether the key file exists and its mode: never its contents.
  if [ -s "$VTC_API_KEY_FILE" ]; then
    mode="$(stat -c %a "$VTC_API_KEY_FILE" 2>/dev/null || stat -f %Lp "$VTC_API_KEY_FILE" 2>/dev/null)"
    echo "key file: present, mode ${mode:-unknown}"
  else
    echo "key file: missing"
  fi

  section "configuration"
  "$PY" "$VTC_REPO/server.py" --print-config
  show_file "$VTC_STATE_DIR/install.env"

  section "service definition"
  if [ "$os" = Darwin ]; then show_file "$(vtc_plist_path)"; else show_file "$(vtc_unit_path)"; fi

  section "service manager"
  if [ "$os" = Darwin ]; then
    run "$LAUNCHCTL" print "gui/$(id -u)/$VTC_LABEL"
    echo "--- launchd.err.log (last 200 lines)"
    tail -n 200 "$VTC_LOG_DIR/launchd.err.log" 2>&1
    echo "--- launchd.out.log (last 200 lines)"
    tail -n 200 "$VTC_LOG_DIR/launchd.out.log" 2>&1
  else
    run "$SYSTEMCTL" --user status "$VTC_UNIT_NAME" --no-pager
    run journalctl --user -u "$VTC_UNIT_NAME" -n 200 --no-pager
  fi

  section "ping"
  run "$PY" "$VTC_REPO/client.py" ping

  if [ "$all" = 1 ]; then
    section "server.log (all files)"
    for f in "$VTC_LOG_FILE.3" "$VTC_LOG_FILE.2" "$VTC_LOG_FILE.1" "$VTC_LOG_FILE"; do
      [ -f "$f" ] && show_file "$f"
    done
  else
    section "server.log (last 500 lines)"
    tail -n 500 "$VTC_LOG_FILE" 2>&1
  fi
} > "$out"

echo "Wrote $out"
echo "It contains what you dictated recently: review it, then send it for investigation."
