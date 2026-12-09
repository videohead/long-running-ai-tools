#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
evidence_dir="$project_dir/evidence"
request_id="reassignment-$(date +%s)"
report="$evidence_dir/$request_id.json"
worker_a=task-platform-worker-1
worker_b=task-platform-worker-b-1

compose() {
  docker compose \
    -p task-platform \
    -f "$project_dir/compose.yaml" \
    -f "$project_dir/compose.ports.yaml" \
    --env-file "$project_dir/.env.local" \
    "$@"
}

restore() {
  docker kill --signal CONT "$worker_a" >/dev/null 2>&1 || true
  compose --profile reassignment stop worker-b >/dev/null 2>&1 || true
  compose up -d --wait worker >/dev/null 2>&1 || true
}
trap restore EXIT INT TERM

mkdir -p "$evidence_dir"
compose --profile reassignment stop worker-b >/dev/null 2>&1 || true
compose up -d --wait worker checkpoint-postgres >/dev/null

run_cli() {
  compose run --rm --no-deps --entrypoint python gateway \
    -m task_platform.reassignment_cli "$@"
}

run_id=$(run_cli trigger "$request_id" --wait-seconds 120 | tail -1)
test -n "$run_id"

checkpoint_written=false
for attempt in $(seq 1 240); do
  if compose logs --no-color --tail 240 worker | grep -q \
    "reassignment.checkpoint_written.*$request_id"; then
    checkpoint_written=true
    break
  fi
done
test "$checkpoint_written" = true

worker_a_id=$(compose logs --no-color --tail 240 worker | \
  grep "reassignment.checkpoint_written.*$request_id" | tail -1 | \
  sed -n 's/.*"worker_id": "\([^"]*\)".*/\1/p')
test -n "$worker_a_id"

compose --profile reassignment up -d --no-deps worker-b >/dev/null
timeout 30 docker logs --follow --since 5s "$worker_b" 2>&1 | \
  grep -m1 'started, waiting for tasks' >/dev/null

docker kill --signal STOP "$worker_a" >/dev/null

timeout 210 docker logs --follow --since 5s "$worker_b" 2>&1 | \
  grep -m1 "reassignment.checkpoint_recovered.*$request_id" >/dev/null

worker_b_id=$(compose --profile reassignment logs --no-color --tail 300 worker-b | \
  grep "reassignment.checkpoint_recovered.*$request_id" | tail -1 | \
  sed -n 's/.*"worker_id": "\([^"]*\)".*/\1/p')
test -n "$worker_b_id"
test "$worker_b_id" != "$worker_a_id"

terminal=false
for attempt in $(seq 1 240); do
  inspection=$(run_cli inspect "$run_id" | tail -1)
  status=$(printf '%s' "$inspection" | jq -r .status)
  if [ "$status" = COMPLETED ]; then
    terminal=true
    break
  fi
  case "$status" in FAILED|CANCELLED) exit 1 ;; esac
done
test "$terminal" = true

test "$(printf '%s' "$inspection" | jq -r .output.worker_id)" = "$worker_b_id"
test "$(printf '%s' "$inspection" | jq -r .output.attempt_number)" -ge 2
test "$(printf '%s' "$inspection" | jq -r .output.checkpoint_recovered)" = true

docker kill --signal CONT "$worker_a" >/dev/null

stale_attempt_observed=false
for attempt in $(seq 1 240); do
  if compose logs --no-color --tail 300 worker | grep \
    "reassignment.completing.*$request_id" | grep -q "$worker_a_id"; then
    stale_attempt_observed=true
    break
  fi
done
test "$stale_attempt_observed" = true

final=$(run_cli inspect "$run_id" | tail -1)
test "$(printf '%s' "$final" | jq -r .status)" = COMPLETED
test "$(printf '%s' "$final" | jq -r .output.worker_id)" = "$worker_b_id"
test "$(printf '%s' "$final" | jq '[.logs[].structured | select(.event == "reassignment.completing" and .worker_id == $worker)] | length' --arg worker "$worker_b_id")" = 1

checkpoint_rows=$(compose exec -T checkpoint-postgres psql \
  -U task_checkpoint_app -d task_checkpoints -Atc \
  "select count(*) from checkpoints where thread_id='reassign:$request_id'")
test "$checkpoint_rows" -gt 0

printf '%s' "$final" | jq \
  --arg request_id "$request_id" \
  --arg worker_a_id "$worker_a_id" \
  --arg worker_b_id "$worker_b_id" \
  --argjson checkpoint_rows "$checkpoint_rows" \
  '. + {request_id:$request_id,worker_a_id:$worker_a_id,worker_b_id:$worker_b_id,checkpoint_rows:$checkpoint_rows,stale_worker_resumed:true,stale_completion_attempt_observed:true,authoritative_worker_id:.output.worker_id}' \
  > "$report"

restore
trap - EXIT INT TERM
printf '%s\n' "$report"