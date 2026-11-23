#!/usr/bin/env bash
# Installs voice-to-claude as a per-user background service (no root needed).
# Safe to run again, e.g. after `git pull` or after moving this folder.
# Builds a private Python environment, stores your Anthropic API key and checks it.
# --set-key replaces the stored API key (asks for it, or takes ANTHROPIC_API_KEY without a terminal).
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

key_from_env() {
  printf '%s\n' "$ANTHROPIC_API_KEY" | vtc_write_key "$KEY_CANDIDATE" \
    || vtc_die "could not save the API key to $KEY_CANDIDATE"
  KEY_SOURCE=env
  echo "Using the API key from ANTHROPIC_API_KEY"
}

# Sets KEY_SOURCE to existing, env or prompt. A new key goes to the candidate file
# $VTC_API_KEY_FILE.new and replaces the stored key only once check_key accepts it.
# The key only ever travels through stdin (printf is a shell builtin, never in argv).
setup_key() {
  local set_key="$1" key=""
  KEY_CANDIDATE="$VTC_API_KEY_FILE.new"
  # A candidate left by an interrupted run is never used; remove ours on any exit.
  rm -f -- "$KEY_CANDIDATE"
  trap 'rm -f -- "$KEY_CANDIDATE"' EXIT
  if [ "$set_key" = 0 ] && [ -s "$VTC_API_KEY_FILE" ]; then
    KEY_SOURCE=existing
    # A key file made by hand may have a loose mode; never chmod through a symlink.
    [ -L "$VTC_API_KEY_FILE" ] || chmod 600 "$VTC_API_KEY_FILE" || true
    echo "Using the stored API key ($VTC_API_KEY_FILE)"
  elif [ "$set_key" = 0 ] && [ -n "${ANTHROPIC_API_KEY:-}" ]; then
    key_from_env
  elif [ -t 0 ]; then
    read -r -s -p "Anthropic API key (from console.anthropic.com): " key || true
    echo
    [ -n "${key//[[:space:]]/}" ] || vtc_die "no API key entered"
    printf '%s\n' "$key" | vtc_write_key "$KEY_CANDIDATE" \
      || vtc_die "could not save the API key to $KEY_CANDIDATE"
    key=""
    KEY_SOURCE=prompt
  elif [ -n "${ANTHROPIC_API_KEY:-}" ]; then
    key_from_env
  else
    vtc_die "No API key. Run ./install.sh in a terminal, or: ANTHROPIC_API_KEY=sk-ant-... ./install.sh"
  fi
}

# A new key that the API rejects is dropped and the stored key stays untouched. A new key
# is kept when the check fails for another reason (network, credit, ...).
check_key() {
  local rc=0 from
  echo "Checking the API key with one tiny request..."
  if [ "$KEY_SOURCE" = existing ]; then
    "$PY" "$VTC_REPO/client.py" check-api || rc=$?
    [ "$rc" = 0 ] && return 0
    [ "$rc" = 3 ] && vtc_die "The stored API key was rejected. Replace it: ./install.sh --set-key"
  else
    VTC_API_KEY_FILE="$KEY_CANDIDATE" "$PY" "$VTC_REPO/client.py" check-api || rc=$?
    if [ "$rc" = 3 ]; then
      rm -f -- "$KEY_CANDIDATE"
      if [ "$KEY_SOURCE" = env ]; then from=ANTHROPIC_API_KEY; else from="what you typed"; fi
      vtc_die "The API key was rejected (it came from $from). Re-run ./install.sh with a valid key."
    fi
    mv -f -- "$KEY_CANDIDATE" "$VTC_API_KEY_FILE" || vtc_die "could not save the API key to $VTC_API_KEY_FILE"
    [ "$rc" = 0 ] && return 0
  fi
  vtc_die "The API check failed (see above). If the key is wrong, replace it: ./install.sh --set-key"
}

main() {
  local os arg set_key=0
  for arg in "$@"; do
    case "$arg" in
      --set-key) set_key=1 ;;
      -h|--help) echo "usage: $0 [--set-key]"; exit 0 ;;
      *) vtc_die "unknown option: $arg (usage: $0 [--set-key])" ;;
    esac
  done
  os="$(vtc_os)"
  vtc_load_config
  vtc_migrate_model

  echo "== Checking prerequisites"
  vtc_build_venv
  echo "python: $PY"
  mkdir -p "$VTC_STATE_DIR" "$VTC_LOG_DIR"

  echo "== API key"
  setup_key "$set_key"
  check_key

  # Left over from the claude -p backend, which used it as claude's working directory.
  if [ -e "$VTC_STATE_DIR/work" ] || [ -L "$VTC_STATE_DIR/work" ]; then
    rm -rf -- "$VTC_STATE_DIR/work"
  fi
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
