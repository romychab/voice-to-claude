#!/usr/bin/env bash
# Stops and removes the voice-to-claude service. --purge also deletes its logs and state.
# Never touches this folder, the claude executable or ~/.claude.
set -euo pipefail
VTC_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$VTC_REPO/lib/common.sh"

purge=0
for arg in "$@"; do
  case "$arg" in
    --purge) purge=1 ;;
    -h|--help) echo "usage: $0 [--purge]"; exit 0 ;;
    *) vtc_die "unknown option: $arg (usage: $0 [--purge])" ;;
  esac
done

os="$(vtc_os)"
vtc_load_config

case "$os" in
  Linux)
    unit="$(vtc_unit_path)"
    "$SYSTEMCTL" --user disable --now "$VTC_UNIT_NAME" >/dev/null 2>&1 || true
    rm -f "$unit"
    "$SYSTEMCTL" --user daemon-reload || true
    "$SYSTEMCTL" --user reset-failed "$VTC_UNIT_NAME" >/dev/null 2>&1 || true
    echo "Removed $unit"
    ;;
  Darwin)
    plist="$(vtc_plist_path)"
    "$LAUNCHCTL" bootout "gui/$(id -u)/$VTC_LABEL" >/dev/null 2>&1 || true
    rm -f "$plist"
    echo "Removed $plist"
    ;;
esac

if [ "$purge" = 1 ]; then
  vtc_safe_rm_dir "$VTC_STATE_DIR"
  vtc_safe_rm_dir "$VTC_LOG_DIR"
  echo "Deleted logs and state"
else
  echo "Logs kept in $VTC_LOG_DIR (run ./uninstall.sh --purge to delete them)"
fi
