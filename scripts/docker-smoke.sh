#!/usr/bin/env bash
# Docker smoke test: builds the image (unless IMAGE is set and SKIP_BUILD=1),
# runs it with srv hardening flags (read-only rootfs, non-root UID 1000, dropped
# capabilities) and verifies HEALTHCHECK, /api/health and /data persistence.
set -euo pipefail

IMAGE="${IMAGE:-readframe:test}"
NAME="readframe-smoke"
VOLUME="readframe-smoke-data"
APP_PORT="${APP_PORT:-18765}"

cleanup() {
	docker rm -f "$NAME" >/dev/null 2>&1 || true
	docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
	echo "FAIL: $*" >&2
	docker logs "$NAME" >&2 || true
	exit 1
}

wait_healthy() {
	local status="starting"
	for _ in $(seq 1 60); do
		status="$(docker inspect -f '{{.State.Health.Status}}' "$NAME")"
		[ "$status" = "healthy" ] && return 0
		sleep 1
	done
	fail "container did not become healthy (status: $status)"
}

if [ "${SKIP_BUILD:-0}" != "1" ]; then
	docker build -t "$IMAGE" .
fi
cleanup

docker run -d --name "$NAME" \
	--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
	-p "127.0.0.1:$APP_PORT:8765" \
	-v "$VOLUME:/data" \
	"$IMAGE" >/dev/null

wait_healthy
echo "ok: HEALTHCHECK reports healthy"

uid="$(docker exec "$NAME" id -u)"
[ "$uid" = "1000" ] || fail "expected UID 1000, got $uid"
echo "ok: runs as UID $uid"

curl -fsS "http://127.0.0.1:$APP_PORT/api/health" | grep -q '"ok"' || fail "/api/health did not return ok"
echo "ok: /api/health responds"

curl -fsS -X PATCH -H "Origin: http://127.0.0.1:$APP_PORT" "http://127.0.0.1:$APP_PORT/api/settings" \
	-H 'Content-Type: application/json' \
	-d '{"daily_limit":7}' >/dev/null || fail "PATCH /api/settings failed"

docker restart "$NAME" >/dev/null
wait_healthy

curl -fsS "http://127.0.0.1:$APP_PORT/api/state" | grep -q '"daily_limit":7' || fail "settings did not persist across restart"
echo "ok: /data persists across container restart"
echo "Docker smoke test passed"
