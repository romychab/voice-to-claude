#!/usr/bin/env bash
# Runs inside the test container as user 'tester'. The fake claude stands in for the real one.
set -euo pipefail

mkdir -p "$HOME/.local/bin"
ln -sf /repo/tests/fake_claude "$HOME/.local/bin/claude"
export PATH="$HOME/.local/bin:$PATH"

UNIT="$HOME/.config/systemd/user/voice-to-claude.service"
STATE="$HOME/.local/state/voice-to-claude"
fail() { echo "FAIL: $*" >&2; exit 1; }
step() { echo; echo "--- $*"; }
wait_for_ping() {
  local i
  for i in $(seq 1 30); do
    python3 /repo/client.py ping >/dev/null 2>&1 && return 0
    sleep 0.5
  done
  return 1
}

step "install.sh"
/repo/install.sh
systemctl --user is-active --quiet voice-to-claude.service || fail "service not active after install"
python3 /repo/client.py ping || fail "server not answering after install"
grep -qF "VTC_CLAUDE_BIN=$HOME/.local/bin/claude" "$UNIT" || fail "claude symlink path not pinned in the unit"
[ -f "$STATE/install.env" ] || fail "install.env missing"

step "completion through the service"
out="$(python3 /repo/client.py send /repo/samples/01-rambling-request.txt)"
echo "$out" | grep -q '^EN: ' || fail "unexpected completion output: $out"

step "install.sh again (must be safe to repeat)"
/repo/install.sh >/dev/null
systemctl --user is-active --quiet voice-to-claude.service || fail "service not active after reinstall"

step "restart after a crash"
pid="$(systemctl --user show -p MainPID --value voice-to-claude.service)"
kill -9 "$pid"
sleep 1
wait_for_ping || fail "service did not come back after being killed"
new_pid="$(systemctl --user show -p MainPID --value voice-to-claude.service)"
[ "$new_pid" != "$pid" ] || fail "service PID did not change after kill"

step "logs"
grep -q '"event": "startup"' "$STATE/server.log" || fail "no startup event in server.log"
grep -q '"event": "completion"' "$STATE/server.log" || fail "no completion event in server.log"

step "status.sh"
/repo/status.sh || fail "status.sh reported problems"

step "collect-logs.sh"
(cd /tmp && /repo/collect-logs.sh)
report="$(ls /tmp/voice-to-claude-diagnostics-*.txt 2>/dev/null | head -n 1)"
[ -n "$report" ] || fail "no diagnostics file was written"
for needle in "WARNING: this file contains" "===== service definition =====" "ExecStart=" \
              "===== server.log (last 500 lines) =====" '"event": "completion"' "0.0.0 (fake claude)"; do
  grep -qF -- "$needle" "$report" || fail "diagnostics file lacks: $needle"
done

step "uninstall.sh"
/repo/uninstall.sh
[ ! -e "$UNIT" ] || fail "unit file still present"
if python3 /repo/client.py ping >/dev/null 2>&1; then fail "server still answering after uninstall"; fi
[ -d "$STATE" ] || fail "uninstall without --purge removed the logs"
if status_out="$(/repo/status.sh 2>&1)"; then fail "status.sh passed with the service removed"; fi
echo "$status_out" | grep -qF "run ./install.sh" || fail "status.sh does not suggest ./install.sh when the server is down: $status_out"

step "uninstall.sh --purge"
/repo/uninstall.sh --purge
[ ! -e "$STATE" ] || fail "--purge left $STATE behind"
[ -x "$HOME/.local/bin/claude" ] || fail "the claude executable was touched"

echo
echo "ALL DOCKER TESTS PASSED"
