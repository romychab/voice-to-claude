#!/usr/bin/env bash
# Stops and removes the voice-to-claude service. --purge also deletes its logs and state,
# including the API key file and the private Python environment. Never touches this folder.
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
  # A key file kept outside the state directory (VTC_API_KEY_FILE) goes too, with any
  # candidate (.new) or temporary file install.sh left next to it.
  case "$VTC_API_KEY_FILE" in
    "$VTC_STATE_DIR"/*) ;;
    *)
      for f in "$VTC_API_KEY_FILE" "$VTC_API_KEY_FILE.new" "$VTC_API_KEY_FILE.tmp" "$VTC_API_KEY_FILE.new.tmp"; do
        if [ -e "$f" ] || [ -L "$f" ]; then
          rm -f -- "$f"
          echo "Deleted $f"
        fi
      done
      ;;
  esac
  echo "Deleted logs and state"
else
  echo "Logs kept in $VTC_LOG_DIR (run ./uninstall.sh --purge to delete them)"
  echo "API key kept in $VTC_API_KEY_FILE (./uninstall.sh --purge deletes it)"
fi
