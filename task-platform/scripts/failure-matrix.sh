#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
evidence_dir="$project_dir/evidence"
run_id=$(date +%s)
report="$evidence_dir/failure-matrix-$run_id.json"
base_url=http://127.0.0.1:8020
subject=vertical-slice
actor=e2e-harness

# The fault-injection overlay enables caller-supplied admission stalls, which
# the post-admission persistence-loss case needs. It is deliberately absent
# from the default stack composition.
compose() {
  docker compose \
    -p task-platform \
    -f "$project_dir/compose.yaml" \
    -f "$project_dir/compose.ports.yaml" \
    -f "$project_dir/compose.fault-injection.yaml" \
    --env-file "$project_dir/.env.local" \
    "$@"
}

# Default composition, without the fault-injection overlay. The restore trap
# uses this so the stack is left in its normal, non-injectable state.
compose_default() {
  docker compose \
    -p task-platform \
    -f "$project_dir/compose.yaml" \
    -f "$project_dir/compose.ports.yaml" \
    --env-file "$project_dir/.env.local" \
    "$@"
}

set -a
. "$project_dir/.env.local"
set +a

auth="Authorization: Bearer $TASK_GATEWAY_SERVICE_TOKEN"
actor_header="X-Actor-ID: $actor"
subject_header="X-Subject-ID: $subject"
mkdir -p "$evidence_dir"

restore() {
  compose_default up -d --wait gateway-postgres checkpoint-postgres gateway worker >/dev/null 2>&1 || true
  cd /opt/core-services/hatchet-control
  ./scripts/control start >/dev/null 2>&1 || true
}
trap restore EXIT INT TERM

record() {
  jq -nc --arg boundary "$1" --arg outcome "$2" --arg detail "$3" \
    '{boundary:$boundary,outcome:$outcome,detail:$detail}' >> "$report"
}

submit() {
  curl -sS -H "$auth" -H "$actor_header" -H "$subject_header" \
    -H 'Content-Type: application/json' --data "$1" "$base_url/v1/tasks"
}

wait_status() {
  task_id=$1
  expected=$2
  for attempt in $(seq 1 240); do
    view=$(curl -fsS -H "$auth" -H "$actor_header" -H "$subject_header" \
      "$base_url/v1/tasks/$task_id")
    current=$(printf '%s' "$view" | jq -r .status)
    if [ "$current" = "$expected" ]; then
      printf '%s' "$view"
      return 0
    fi
    case "$current" in
      completed|failed|cancelled)
        echo "Expected $expected, got $current for $task_id" >&2
        return 1
        ;;
    esac
  done
  echo "Timed out waiting for $task_id to reach $expected" >&2
  return 1
}

trace() {
  curl -fsS -H "$auth" -H "$actor_header" -H "$subject_header" \
    "$base_url/v1/tasks/$1/trace"
}

# HTTP authentication boundary.
code=$(curl -sS -o /tmp/task-gateway-auth -w '%{http_code}' \
  -H 'Content-Type: application/json' \
  --data '{"idempotency_key":"auth-failure","task":{"request_id":"auth-failure","message":"denied"}}' \
  "$base_url/v1/tasks")
test "$code" = 401
record http_auth passed "missing credentials rejected with 401"

# Successful control trace used by policy checks.
control_key="matrix-control-$run_id"
control_payload=$(jq -nc --arg key "$control_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"control",engine:"direct"}}')
control=$(submit "$control_payload")
control_id=$(printf '%s' "$control" | jq -er .platform_task_id)
wait_status "$control_id" completed >/dev/null

# Object authorization boundary.
other_code=$(curl -sS -o /tmp/task-gateway-other -w '%{http_code}' \
  -H "$auth" -H "$actor_header" -H 'X-Subject-ID: other-subject' \
  "$base_url/v1/tasks/$control_id")
missing_code=$(curl -sS -o /tmp/task-gateway-missing -w '%{http_code}' \
  -H "$auth" -H "$actor_header" -H "$subject_header" \
  "$base_url/v1/tasks/00000000-0000-0000-0000-000000000000")
test "$other_code" = 404
test "$missing_code" = 404
cmp -s /tmp/task-gateway-other /tmp/task-gateway-missing
record object_policy passed "cross-subject and missing IDs are indistinguishable"

# Idempotency boundary.
conflict_payload=$(jq -nc --arg key "$control_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"different",engine:"direct"}}')
conflict_code=$(curl -sS -o /tmp/task-gateway-conflict -w '%{http_code}' \
  -H "$auth" -H "$actor_header" -H "$subject_header" \
  -H 'Content-Type: application/json' --data "$conflict_payload" "$base_url/v1/tasks")
test "$conflict_code" = 409
record idempotency passed "conflicting payload rejected with 409"

# Gateway PostgreSQL unavailable before admission.
compose stop gateway-postgres >/dev/null
db_key="matrix-gateway-db-$run_id"
db_payload=$(jq -nc --arg key "$db_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"db down",engine:"direct"}}')
db_code=$(curl -sS -o /tmp/task-gateway-db -w '%{http_code}' \
  -H "$auth" -H "$actor_header" -H "$subject_header" \
  -H 'Content-Type: application/json' --data "$db_payload" "$base_url/v1/tasks")
test "$db_code" = 503
test "$(jq -r .detail.code /tmp/task-gateway-db)" = gateway.database_unavailable
compose up -d --wait gateway-postgres >/dev/null
record gateway_database passed "classified 503 before backend admission"

# Hatchet control-plane unavailable during admission.
cd /opt/core-services/hatchet-control
./scripts/control stop >/dev/null
cd "$project_dir"
hatchet_key="matrix-hatchet-$run_id"
hatchet_payload=$(jq -nc --arg key "$hatchet_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"hatchet down",engine:"direct"}}')
hatchet_code=$(curl -sS -o /tmp/task-gateway-hatchet -w '%{http_code}' \
  -H "$auth" -H "$actor_header" -H "$subject_header" \
  -H 'Content-Type: application/json' --data "$hatchet_payload" "$base_url/v1/tasks")
test "$hatchet_code" = 503
test "$(jq -r .detail.code /tmp/task-gateway-hatchet)" = backend.hatchet_unavailable
hatchet_platform_id=$(jq -er .detail.platform_task_id /tmp/task-gateway-hatchet)
cd /opt/core-services/hatchet-control
./scripts/control start >/dev/null
cd "$project_dir"
hatchet_retry=$(submit "$hatchet_payload")
test "$(printf '%s' "$hatchet_retry" | jq -r .platform_task_id)" = "$hatchet_platform_id"
wait_status "$hatchet_platform_id" completed >/dev/null
hatchet_trace=$(trace "$hatchet_platform_id")
test "$(printf '%s' "$hatchet_trace" | jq '[.gateway_events[].event_type] | any(. == "task.admission_failed")')" = true
record hatchet_admission passed "reserved platform ID recovered after classified Hatchet outage"

# Worker dispatch boundary: truthful queue, then recovery.
compose stop worker >/dev/null
worker_key="matrix-worker-$run_id"
worker_payload=$(jq -nc --arg key "$worker_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"worker down",engine:"direct"}}')
worker_submit=$(submit "$worker_payload")
worker_id=$(printf '%s' "$worker_submit" | jq -er .platform_task_id)
worker_view=$(curl -fsS -H "$auth" -H "$actor_header" -H "$subject_header" "$base_url/v1/tasks/$worker_id")
test "$(printf '%s' "$worker_view" | jq -r .status)" = queued
compose up -d --wait worker >/dev/null
wait_status "$worker_id" completed >/dev/null
record worker_dispatch passed "queued without worker and completed after recovery"

# Execution engine policy boundary.
policy_key="matrix-policy-$run_id"
policy_payload=$(jq -nc --arg key "$policy_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"policy",engine:"direct",failure_mode:"policy"}}')
policy_submit=$(submit "$policy_payload")
policy_id=$(printf '%s' "$policy_submit" | jq -er .platform_task_id)
wait_status "$policy_id" failed >/dev/null
policy_trace=$(trace "$policy_id")
test "$(printf '%s' "$policy_trace" | jq -r '[.backend.logs[].structured | select(.event == "execution.failed")][0].failure.code')" = execution.policy_denied
record execution_engine passed "terminal failure traced as execution.policy_denied"

# LangGraph checkpoint database boundary.
compose stop checkpoint-postgres >/dev/null
checkpoint_key="matrix-checkpoint-$run_id"
checkpoint_payload=$(jq -nc --arg key "$checkpoint_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"checkpoint down",engine:"langgraph"}}')
checkpoint_submit=$(submit "$checkpoint_payload")
checkpoint_id=$(printf '%s' "$checkpoint_submit" | jq -er .platform_task_id)
wait_status "$checkpoint_id" failed >/dev/null
checkpoint_trace=$(trace "$checkpoint_id")
test "$(printf '%s' "$checkpoint_trace" | jq -r '[.backend.logs[].structured | select(.event == "execution.failed")][0].failure.code')" = dependency.unavailable
compose up -d --wait checkpoint-postgres >/dev/null
record langgraph_checkpoint passed "terminal failure traced as dependency.unavailable"

# Post-Hatchet/pre-bind Gateway persistence boundary.
bind_key="matrix-post-admit-$run_id"
bind_payload=$(jq -nc --arg key "$bind_key" \
  '{idempotency_key:$key,admission_pause_seconds:10,task:{request_id:$key,message:"post admit",engine:"direct"}}')
curl -sS -o /tmp/task-gateway-post-admit -w '%{http_code}' \
  -H "$auth" -H "$actor_header" -H "$subject_header" \
  -H 'Content-Type: application/json' --data "$bind_payload" "$base_url/v1/tasks" \
  >/tmp/task-gateway-post-admit-code &
curl_pid=$!
for attempt in $(seq 1 240); do
  if compose logs --no-color --tail 200 worker | grep -q "$bind_key"; then
    break
  fi
done
compose stop gateway-postgres >/dev/null
wait "$curl_pid"
test "$(cat /tmp/task-gateway-post-admit-code)" = 503
post_admit_id=$(jq -er .detail.platform_task_id /tmp/task-gateway-post-admit)
compose up -d --wait gateway-postgres >/dev/null
recovery_payload=$(jq -nc --arg key "$bind_key" \
  '{idempotency_key:$key,task:{request_id:$key,message:"post admit",engine:"direct"}}')
recovered=$(submit "$recovery_payload")
test "$(printf '%s' "$recovered" | jq -r .platform_task_id)" = "$post_admit_id"
wait_status "$post_admit_id" completed >/dev/null
record post_admission_persistence passed "journal recovered same platform task after bind outage"

restore
trap - EXIT INT TERM
jq -s '.' "$report" > "$report.tmp"
mv "$report.tmp" "$report"
printf '%s\n' "$report"