#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
target_dir=${TASK_PLATFORM_DIR:-/opt/core-services/task-platform}
target_file="$target_dir/.env.hatchet"
tenant_id=707d0855-80ab-4e1f-a156-f1c4546cbf52
base_url=${HATCHET_PUBLIC_URL:-https://hatchet.videohead.duckdns.org}

if [ -e "$target_file" ]; then
  echo "$target_file already exists; leaving scoped tokens unchanged."
  exit 0
fi

set -a
. "$project_dir/.env"
set +a

cookie_jar=$(mktemp)
worker_response=$(mktemp)
client_response=$(mktemp)
trap 'rm -f "$cookie_jar" "$worker_response" "$client_response"' EXIT

login_payload=$(jq -nc \
  --arg email "$HATCHET_ADMIN_EMAIL" \
  --arg password "$HATCHET_ADMIN_PASSWORD" \
  '{email:$email,password:$password}')

login_code=$(curl -sS -o /dev/null -w '%{http_code}' \
  -c "$cookie_jar" \
  -H 'Content-Type: application/json' \
  --data "$login_payload" \
  "$base_url/api/v1/users/login")
test "$login_code" = 200

create_token() {
  name=$1
  capabilities=$2
  output=$3
  payload=$(jq -nc \
    --arg name "$name" \
    --arg expires_in 31536000s \
    --argjson capabilities "$capabilities" \
    '{name:$name,expiresIn:$expires_in,capabilities:$capabilities}')
  curl -fsS -b "$cookie_jar" \
    -H 'Content-Type: application/json' \
    --data "$payload" \
    "$base_url/api/v1/tenants/$tenant_id/api-tokens" > "$output"
}

create_token core-services-test-worker '["worker"]' "$worker_response"
create_token core-services-test-client '["runs:trigger","runs:read","runs:manage"]' "$client_response"

worker_token=$(jq -er '.token' "$worker_response")
client_token=$(jq -er '.token' "$client_response")

mkdir -p "$target_dir"
umask 077
{
  printf 'HATCHET_CLIENT_HOST_PORT=%s\n' '127.0.0.1:17077'
  printf 'HATCHET_CLIENT_NAMESPACE=%s\n' 'core_services_test'
  printf 'HATCHET_CLIENT_SERVER_URL=%s\n' "$base_url"
  printf 'HATCHET_CLIENT_TLS_STRATEGY=%s\n' 'none'
  printf 'HATCHET_CLIENT_TOKEN=%s\n' "$worker_token"
  printf 'HATCHET_TRIGGER_TOKEN=%s\n' "$client_token"
} > "$target_file"
chmod 600 "$target_file"

echo "Created $target_file with scoped worker and task-client tokens."