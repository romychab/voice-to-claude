#!/usr/bin/env bash
# Runs the install-script tests in a throwaway Ubuntu + systemd container.
# On the host it only uses Docker's image/container store; the repo is mounted read-only.
# --privileged is needed for systemd as PID 1; it applies only to this short-lived container.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE="voice-to-claude-test:latest"
NAME="vtc-test-$$"

docker build --quiet --tag "$IMAGE" "$REPO/tests/docker" >/dev/null
docker run --detach --name "$NAME" --privileged --cgroupns=host \
  --volume /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock \
  --volume "$REPO:/repo:ro" "$IMAGE" >/dev/null
trap 'docker rm --force "$NAME" >/dev/null 2>&1 || true' EXIT

uid="$(docker exec "$NAME" id -u tester)"
for _ in $(seq 1 60); do
  docker exec "$NAME" systemctl is-active --quiet "user@$uid.service" && break
  sleep 1
done
if ! docker exec "$NAME" systemctl is-active --quiet "user@$uid.service"; then
  echo "systemd user manager for 'tester' did not start" >&2
  docker exec "$NAME" systemctl status "user@$uid.service" --no-pager || true
  exit 1
fi

docker exec --user tester --workdir /home/tester \
  --env HOME=/home/tester \
  --env XDG_RUNTIME_DIR="/run/user/$uid" \
  --env DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
  "$NAME" bash /repo/tests/docker/in_container.sh
