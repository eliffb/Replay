#!/usr/bin/env bash
# Starts the stack of docker-compose.prod.yml the way the README says, runs two
# runs through it (one needs a person's approval) and removes everything again.
#   bash deploy/smoke.sh
# It uses its own project name, so it never touches the volumes of a stack you
# run for real.
set -euo pipefail
cd "$(dirname "$0")/.."

export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-smoke$(date +%s)}"
export REPLAY_API_TOKEN="${REPLAY_API_TOKEN:-smoke-token-$(date +%s)}"
export REPLAY_API_PORT="${REPLAY_API_PORT:-18080}"
compose=(docker compose -p replay-smoke -f docker-compose.prod.yml)
cli() { "${compose[@]}" exec -T api replay "$@"; }
uuid() { grep -oE '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' | head -n 1; }

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then "${compose[@]}" logs --tail 40 || true; fi
  "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  exit "$status"
}
trap cleanup EXIT

wait_for() {  # wait_for <run id> <status>
  for _ in $(seq 1 40); do
    if cli runs show "$1" | grep -q "^status:  $2"; then return 0; fi
    sleep 1
  done
  echo "run $1 did not reach $2" >&2
  cli runs show "$1" >&2 || true
  return 1
}

"${compose[@]}" up -d --build --wait

echo "== a run"
run=$(cli runs create "say hello" --model single_tool | uuid)
wait_for "$run" succeeded

echo "== a run that needs approval"
paid=$(cli runs create "pay" --model payment --tool fake_payment | uuid)
for _ in $(seq 1 40); do
  approval=$(cli approvals list | uuid || true)
  [ -n "$approval" ] && break
  sleep 1
done
[ -n "${approval:-}" ] || { echo "no approval was asked for" >&2; exit 1; }
wait_for "$paid" waiting_approval
cli approvals approve "$approval" --by smoke-test >/dev/null
wait_for "$paid" succeeded

echo "== the API and the panel"
curl -fsS "http://127.0.0.1:${REPLAY_API_PORT}/healthz" | grep -q ok
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${REPLAY_API_PORT}/panel")" = 401 ]
[ "$(curl -s -o /dev/null -w '%{http_code}' -H 'Authorization: Bearer wrong' "http://127.0.0.1:${REPLAY_API_PORT}/panel")" = 401 ]
curl -fsS -H "Authorization: Bearer ${REPLAY_API_TOKEN}" "http://127.0.0.1:${REPLAY_API_PORT}/panel" | grep -q "$run"

echo "== the processes are not root"
[ "$("${compose[@]}" exec -T worker id -u)" != 0 ]

echo "smoke test passed"
