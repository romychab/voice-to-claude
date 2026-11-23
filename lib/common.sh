# Shared helpers for install.sh, uninstall.sh, status.sh and collect-logs.sh.
# The caller sets VTC_REPO before sourcing. Must work with bash 3.2 (macOS) and
# avoid GNU-only tool flags. Nothing here needs root.

VTC_LABEL="dev.voice-to-claude"
VTC_UNIT_NAME="voice-to-claude.service"
SYSTEMCTL="${VTC_SYSTEMCTL:-systemctl}"
LAUNCHCTL="${VTC_LAUNCHCTL:-launchctl}"

vtc_die() {
  echo "voice-to-claude: $*" >&2
  exit 1
}

vtc_os() {
  case "$(uname -s)" in
    Linux) echo Linux ;;
    Darwin) echo Darwin ;;
    *) vtc_die "unsupported OS $(uname -s): only Linux and macOS are supported" ;;
  esac
}

vtc_python() {
  local py
  py="${VTC_PYTHON:-$(command -v python3 || true)}"
  [ -n "$py" ] || vtc_die "python3 not found. Install Python 3.8+ (macOS: xcode-select --install, Ubuntu: sudo apt install python3)"
  "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null \
    || vtc_die "$py is not a working Python 3.8+"
  echo "$py"
}

# A Python 3.10+ for the service's private environment (the anthropic SDK needs it).
vtc_python310() {
  local c py
  for c in "${VTC_PYTHON:-}" python3 python3.13 python3.12 python3.11 python3.10; do
    [ -n "$c" ] || continue
    py="$(command -v "$c" 2>/dev/null || true)"
    [ -n "$py" ] || continue
    if "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      echo "$py"
      return 0
    fi
  done
  vtc_die "Python 3.10+ is needed. macOS: brew install python. Ubuntu: sudo apt install python3 python3-venv"
}

# True when the private environment exists and can import the SDK.
vtc_venv_ok() {
  "$VTC_VENV/bin/python" -c 'import anthropic' >/dev/null 2>&1
}

# Sets and exports PY and all VTC_* settings. Values saved by install.sh in
# install.env are used unless the caller's environment already sets them.
vtc_load_config() {
  local state cfg
  PY="$(vtc_python)"
  export PY
  state="$("$PY" "$VTC_REPO/server.py" --get VTC_STATE_DIR)" || vtc_die "invalid configuration"
  if [ -f "$state/install.env" ]; then
    . "$state/install.env"
  fi
  cfg="$("$PY" "$VTC_REPO/server.py" --print-config)" || vtc_die "invalid configuration"
  eval "$cfg"
  export VTC_PORT VTC_MODEL VTC_TIMEOUT VTC_PROMPT_FILE VTC_STATE_DIR \
    VTC_LOG_DIR VTC_LOG_FILE VTC_LOG_LEVEL VTC_API_KEY_FILE VTC_API_BASE_URL VTC_VENV
  # Prefer the private environment; keep the bootstrap Python until install builds it.
  if vtc_venv_ok; then
    PY="$VTC_VENV/bin/python"
    VTC_VENV_OK=1
  else
    VTC_VENV_OK=0
  fi
  export PY VTC_VENV_OK
}

vtc_unit_path() {
  echo "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$VTC_UNIT_NAME"
}

vtc_plist_path() {
  echo "$HOME/Library/LaunchAgents/$VTC_LABEL.plist"
}

# PATH for the service: services do not inherit the login shell's PATH.
vtc_service_path() {
  printf '%s:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin' "$(dirname "$PY")"
}

vtc_shquote() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

vtc_write_install_env() {
  local name value
  {
    echo "# Written by install.sh. Variables already set in the environment take precedence."
    for name in VTC_PORT VTC_MODEL VTC_TIMEOUT VTC_LOG_LEVEL VTC_API_KEY_FILE VTC_API_BASE_URL VTC_VENV; do
      eval "value=\"\${$name}\""
      printf '[ -n "${%s+x}" ] || %s=%s; export %s\n' "$name" "$name" "$(vtc_shquote "$value")" "$name"
    done
  } > "$VTC_STATE_DIR/install.env"
}

# Claude Code model aliases saved by older installs are not API model names.
vtc_migrate_model() {
  local new
  case "${VTC_MODEL:-}" in
    # All three go to the default: the service sends thinking turned off, which larger models reject.
    haiku|sonnet|opus) new=claude-haiku-5-5 ;;
    *) return 0 ;;
  esac
  echo "Model setting '$VTC_MODEL' was a Claude Code alias; now using $new"
  VTC_MODEL="$new"
}

# Reads the API key from stdin (never argv) and stores it privately in FILE.
vtc_write_key() {
  local file="$1" key
  IFS= read -r key || true
  key="${key//[[:space:]]/}"
  [ -n "$key" ] || return 1
  # A leftover .tmp could have a looser mode or be a symlink: start from nothing.
  rm -f -- "$file.tmp"
  (
    umask 077
    printf '%s\n' "$key" > "$file.tmp"
  ) || { rm -f -- "$file.tmp"; return 1; }
  chmod 600 "$file.tmp" && mv "$file.tmp" "$file" || { rm -f -- "$file.tmp"; return 1; }
}

# True only for our own default environment: exactly $VTC_STATE_DIR/venv, with
# no ".." component. Anything else is never deleted.
vtc_venv_removable() {
  [ -n "${HOME:-}" ] && [ -n "${VTC_STATE_DIR:-}" ] || return 1
  case "$1" in
    */../* | */.. | ../*) return 1 ;;
  esac
  [ "$1" = "$VTC_STATE_DIR/venv" ]
}

# Creates or repairs the private environment and installs requirements.txt into it.
# Needs VTC_REPO, VTC_STATE_DIR and VTC_VENV from the caller.
vtc_build_venv() {
  local base
  base="$(vtc_python310)" || exit 1
  if ! vtc_venv_ok; then
    if vtc_venv_removable "$VTC_VENV"; then
      rm -rf -- "$VTC_VENV"
    elif [ -e "$VTC_VENV" ] || [ -L "$VTC_VENV" ]; then
      vtc_die "VTC_VENV=$VTC_VENV does not work (missing or no anthropic). Fix it, or remove it yourself, then re-run ./install.sh"
    fi
    "$base" -m venv "$VTC_VENV" || vtc_die "python3-venv is missing: sudo apt install python3-venv"
  fi
  "$VTC_VENV/bin/python" -m pip install -q -r "$VTC_REPO/requirements.txt" \
    || vtc_die "could not install requirements.txt into $VTC_VENV"
  PY="$VTC_VENV/bin/python"
  export PY
}

# systemd quoting: backslash and double quote are escaped, % is doubled.
vtc_systemd_escape() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/%/%%/g'
}

vtc_render_systemd_unit() {
  cat <<EOF
[Unit]
Description=voice-to-claude: local post-processing provider for Handy (Claude API)

[Service]
Type=simple
ExecStart="$(vtc_systemd_escape "$PY")" "$(vtc_systemd_escape "$VTC_REPO/server.py")"
Environment="PATH=$(vtc_systemd_escape "$VTC_SERVICE_PATH")"
Environment="VTC_PORT=$(vtc_systemd_escape "$VTC_PORT")"
Environment="VTC_MODEL=$(vtc_systemd_escape "$VTC_MODEL")"
Environment="VTC_TIMEOUT=$(vtc_systemd_escape "$VTC_TIMEOUT")"
Environment="VTC_LOG_LEVEL=$(vtc_systemd_escape "$VTC_LOG_LEVEL")"
Environment="VTC_API_KEY_FILE=$(vtc_systemd_escape "$VTC_API_KEY_FILE")"
Environment="VTC_API_BASE_URL=$(vtc_systemd_escape "$VTC_API_BASE_URL")"
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
}

vtc_xml_escape() {
  printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

vtc_render_launchd_plist() {
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$VTC_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(vtc_xml_escape "$PY")</string>
    <string>$(vtc_xml_escape "$VTC_REPO/server.py")</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>$(vtc_xml_escape "$VTC_SERVICE_PATH")</string>
    <key>VTC_PORT</key>
    <string>$(vtc_xml_escape "$VTC_PORT")</string>
    <key>VTC_MODEL</key>
    <string>$(vtc_xml_escape "$VTC_MODEL")</string>
    <key>VTC_TIMEOUT</key>
    <string>$(vtc_xml_escape "$VTC_TIMEOUT")</string>
    <key>VTC_LOG_LEVEL</key>
    <string>$(vtc_xml_escape "$VTC_LOG_LEVEL")</string>
    <key>VTC_API_KEY_FILE</key>
    <string>$(vtc_xml_escape "$VTC_API_KEY_FILE")</string>
    <key>VTC_API_BASE_URL</key>
    <string>$(vtc_xml_escape "$VTC_API_BASE_URL")</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$(vtc_xml_escape "$VTC_LOG_DIR/launchd.out.log")</string>
  <key>StandardErrorPath</key>
  <string>$(vtc_xml_escape "$VTC_LOG_DIR/launchd.err.log")</string>
</dict>
</plist>
EOF
}

vtc_wait_for_server() {
  local i
  for i in $(seq 1 40); do
    "$PY" "$VTC_REPO/client.py" ping >/dev/null 2>&1 && return 0
    sleep 0.5
  done
  return 1
}

# Deletes a directory only if it is our own: somewhere under $HOME and named voice-to-claude.
vtc_safe_rm_dir() {
  case "$1" in
    "$HOME"/*/voice-to-claude) rm -rf -- "$1" ;;
    *) echo "voice-to-claude: not deleting unexpected path: $1" >&2 ;;
  esac
}
