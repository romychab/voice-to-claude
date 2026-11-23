#!/usr/bin/env bash
# Runs inside the test container as user 'tester'. tests/fake_api.py stands in for the Claude API.
set -euo pipefail

UNIT="$HOME/.config/systemd/user/voice-to-claude.service"
STATE="$HOME/.local/state/voice-to-claude"
KEY="$STATE/api-key"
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

python3 /repo/tests/fake_api.py --port 18080 --reject-key sk-bad & FAKE_PID=$!
export VTC_API_BASE_URL=http://127.0.0.1:18080
for _ in $(seq 1 40); do
  (exec 3<>/dev/tcp/127.0.0.1/18080) 2>/dev/null && break
  sleep 0.25
done

step "install.sh without a key or a terminal stops"
if out="$(env -u ANTHROPIC_API_KEY /repo/install.sh </dev/null 2>&1)"; then fail "install passed without a key"; fi
echo "$out" | grep -qF "No API key. Run ./install.sh in a terminal, or: ANTHROPIC_API_KEY=sk-ant-... ./install.sh" \
  || fail "unexpected no-key message: $out"

step "install.sh with a rejected key keeps nothing"
if ANTHROPIC_API_KEY=sk-bad /repo/install.sh </dev/null; then fail "install passed with a rejected key"; fi
[ ! -e "$KEY" ] || fail "rejected key was kept"
[ ! -e "$KEY.new" ] || fail "rejected candidate key was left behind"

step "install.sh"
ANTHROPIC_API_KEY=sk-test /repo/install.sh </dev/null
systemctl --user is-active --quiet voice-to-claude.service || fail "service not active after install"
python3 /repo/client.py ping || fail "server not answering after install"
[ -f "$STATE/install.env" ] || fail "install.env missing"
[ "$(cat "$KEY")" = sk-test ] || fail "key file content"
[ "$(stat -c %a "$KEY")" = 600 ] || fail "key file mode"
[ -x "$STATE/venv/bin/python" ] || fail "private environment missing"
grep -qF "ExecStart=\"$STATE/venv/bin/python\"" "$UNIT" || fail "service does not use the private environment"
! grep -rqF sk-test "$UNIT" "$STATE/install.env" || fail "key leaked into service files"

step "completion through the service"
out="$(python3 /repo/client.py send /repo/samples/01-rambling-request.txt)"
echo "$out" | grep -q '^EN: ' || fail "unexpected completion output: $out"

step "install.sh again keeps the stored key and removes claude's old working directory"
mkdir -p "$STATE/work/sub"
printf 'sk-stale\n' > "$KEY.new"  # as if an earlier run had been interrupted
ANTHROPIC_API_KEY=sk-other /repo/install.sh </dev/null >/dev/null
[ "$(cat "$KEY")" = sk-test ] || fail "re-run replaced the stored key"
[ ! -e "$KEY.new" ] || fail "stale candidate key file left behind"
[ ! -e "$STATE/work" ] || fail "old work directory still present"
systemctl --user is-active --quiet voice-to-claude.service || fail "service not active after reinstall"

step "install.sh with a failing API check keeps the key"
if out="$(VTC_API_BASE_URL=http://127.0.0.1:1 /repo/install.sh </dev/null 2>&1)"; then fail "install passed with the API unreachable"; fi
echo "$out" | grep -qF "The API check failed (see above). If the key is wrong, replace it: ./install.sh --set-key" \
  || fail "unexpected API-failure message: $out"
[ "$(cat "$KEY")" = sk-test ] || fail "a failed API check changed the stored key"

step "install.sh with a rejected stored key keeps it"
printf 'sk-bad\n' > "$KEY"
if out="$(ANTHROPIC_API_KEY=sk-test /repo/install.sh </dev/null 2>&1)"; then fail "install passed with a rejected stored key"; fi
echo "$out" | grep -qF "The stored API key was rejected. Replace it: ./install.sh --set-key" \
  || fail "unexpected stored-key message: $out"
[ "$(cat "$KEY")" = sk-bad ] || fail "the rejected stored key was not kept"

step "install.sh --set-key with a failing API check (not a rejection) keeps the new key"
if out="$(ANTHROPIC_API_KEY=sk-net VTC_API_BASE_URL=http://127.0.0.1:1 /repo/install.sh --set-key </dev/null 2>&1)"; then
  fail "install passed with the API unreachable"
fi
echo "$out" | grep -qF "The API check failed (see above). If the key is wrong, replace it: ./install.sh --set-key" \
  || fail "unexpected API-failure message: $out"
[ "$(cat "$KEY")" = sk-net ] || fail "the new key was not kept after a non-auth failure"
[ "$(stat -c %a "$KEY")" = 600 ] || fail "key file mode after a non-auth failure"
[ ! -e "$KEY.new" ] || fail "candidate key file left behind after a non-auth failure"

step "install.sh --set-key replaces the stored key"
ANTHROPIC_API_KEY=sk-test /repo/install.sh --set-key </dev/null >/dev/null
[ "$(cat "$KEY")" = sk-test ] || fail "--set-key did not replace the key"
[ "$(stat -c %a "$KEY")" = 600 ] || fail "key file mode after --set-key"
systemctl --user is-active --quiet voice-to-claude.service || fail "service not active after --set-key"

step "install.sh --set-key in a terminal: a rejected typed key leaves the stored key alone"
# script(1) gives install.sh a real terminal; the key is typed on its stdin.
if out="$(printf 'sk-bad\n' | script -qefE never -c "/repo/install.sh --set-key" /dev/null 2>&1)"; then
  fail "install passed with a rejected typed key"
fi
echo "$out" | grep -qF "Anthropic API key (from console.anthropic.com): " || fail "no key prompt: $out"
echo "$out" | grep -qF "The API key was rejected (it came from what you typed). Re-run ./install.sh with a valid key." \
  || fail "unexpected typed-key message: $out"
[ "$(cat "$KEY")" = sk-test ] || fail "a rejected --set-key destroyed the stored key"
[ "$(stat -c %a "$KEY")" = 600 ] || fail "stored key file mode after a rejected --set-key"
[ ! -e "$KEY.new" ] || fail "rejected candidate key file left behind"

step "install.sh --set-key in a terminal: a typed key replaces the stored one"
printf 'sk-old\n' > "$KEY"
printf 'sk-test\n' | script -qefE never -c "/repo/install.sh --set-key" /dev/null >/dev/null 2>&1 \
  || fail "install with a typed key failed"
[ "$(cat "$KEY")" = sk-test ] || fail "typed key not stored"
[ "$(stat -c %a "$KEY")" = 600 ] || fail "key file mode after typing the key"
[ ! -e "$KEY.new" ] || fail "candidate key file left behind after typing the key"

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
! grep -qF sk-test "$STATE/server.log" || fail "key leaked into server.log"

step "status.sh"
/repo/status.sh || fail "status.sh reported problems"

step "collect-logs.sh"
(cd /tmp && /repo/collect-logs.sh)
report="$(ls /tmp/voice-to-claude-diagnostics-*.txt 2>/dev/null | head -n 1)"
[ -n "$report" ] || fail "no diagnostics file was written"
for needle in "WARNING: this file contains" "===== service definition =====" "ExecStart=" \
              "===== server.log (last 500 lines) =====" '"event": "completion"' "anthropic 2.13.0" \
              "key file: present, mode 600"; do
  grep -qF -- "$needle" "$report" || fail "diagnostics file lacks: $needle"
done
! grep -qF sk-test "$report" || fail "key leaked into the diagnostics file"

step "uninstall.sh"
uninstall_out="$(/repo/uninstall.sh)"
echo "$uninstall_out"
[ ! -e "$UNIT" ] || fail "unit file still present"
if python3 /repo/client.py ping >/dev/null 2>&1; then fail "server still answering after uninstall"; fi
[ -d "$STATE" ] || fail "uninstall without --purge removed the logs"
[ "$(cat "$KEY")" = sk-test ] || fail "uninstall without --purge removed the API key"
echo "$uninstall_out" | grep -qF "API key kept in $KEY" || fail "uninstall does not say the key was kept"
if status_out="$(/repo/status.sh 2>&1)"; then fail "status.sh passed with the service removed"; fi
echo "$status_out" | grep -qF "run ./install.sh" || fail "status.sh does not suggest ./install.sh when the server is down: $status_out"

step "uninstall.sh --purge (also deletes a key file kept outside the state directory)"
OUTSIDE_KEY="$HOME/elsewhere/api-key"
mkdir -p "$(dirname "$OUTSIDE_KEY")"
echo sk-elsewhere > "$OUTSIDE_KEY"
echo sk-leftover > "$OUTSIDE_KEY.new"
VTC_API_KEY_FILE="$OUTSIDE_KEY" /repo/uninstall.sh --purge
[ ! -e "$STATE" ] || fail "--purge left $STATE behind"
[ ! -e "$KEY" ] || fail "--purge left the API key behind"
[ ! -e "$OUTSIDE_KEY" ] || fail "--purge left the key file outside the state directory behind"
[ ! -e "$OUTSIDE_KEY.new" ] || fail "--purge left the candidate key file outside the state directory behind"
[ -d "$HOME/elsewhere" ] || fail "--purge removed the directory holding the outside key file"

kill "$FAKE_PID"

echo
echo "ALL DOCKER TESTS PASSED"
