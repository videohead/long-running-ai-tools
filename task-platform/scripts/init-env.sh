#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
env_file="$project_dir/.env.local"
gateway_token_file="$project_dir/.gateway-token"

write_gateway_token_file() {
  token=$(sed -n 's/^TASK_GATEWAY_SERVICE_TOKEN=//p' "$env_file")
  test -n "$token"
  umask 077
  printf '%s' "$token" > "$gateway_token_file"
  chmod 600 "$gateway_token_file"
}

if [ -e "$env_file" ]; then
  if ! grep -q '^GATEWAY_POSTGRES_PASSWORD=' "$env_file"; then
    printf 'GATEWAY_POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)" >> "$env_file"
  fi
  if ! grep -q '^TASK_GATEWAY_SERVICE_TOKEN=' "$env_file"; then
    printf 'TASK_GATEWAY_SERVICE_TOKEN=%s\n' "$(openssl rand -hex 32)" >> "$env_file"
  fi
  chmod 600 "$env_file"
  write_gateway_token_file
  echo "$env_file already exists; added any missing Gateway secrets."
  exit 0
fi

umask 077
{
  printf 'CHECKPOINT_POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
  printf 'GATEWAY_POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
  printf 'TASK_GATEWAY_SERVICE_TOKEN=%s\n' "$(openssl rand -hex 32)"
} > "$env_file"
chmod 600 "$env_file"
write_gateway_token_file
echo "Created $env_file with mode 0600."
