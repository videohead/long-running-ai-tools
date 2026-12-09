#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
env_file="$project_dir/.env"

cookie_secret() {
  openssl rand -hex 16
}

if [ -e "$env_file" ]; then
  if grep -q '^HATCHET_COOKIE_SECRET=' "$env_file"; then
    sed -i 's/^HATCHET_COOKIE_SECRET=/HATCHET_COOKIE_SECRET_CURRENT=/' "$env_file"
  fi
  current=$(sed -n 's/^HATCHET_COOKIE_SECRET_CURRENT=//p' "$env_file")
  previous=$(sed -n 's/^HATCHET_COOKIE_SECRET_PREVIOUS=//p' "$env_file")
  case ${#current} in
    16|24|32) ;;
    *) sed -i "s/^HATCHET_COOKIE_SECRET_CURRENT=.*/HATCHET_COOKIE_SECRET_CURRENT=$(cookie_secret)/" "$env_file" ;;
  esac
  case ${#previous} in
    16|24|32) ;;
    0) printf 'HATCHET_COOKIE_SECRET_PREVIOUS=%s\n' "$(cookie_secret)" >> "$env_file" ;;
    *) sed -i "s/^HATCHET_COOKIE_SECRET_PREVIOUS=.*/HATCHET_COOKIE_SECRET_PREVIOUS=$(cookie_secret)/" "$env_file" ;;
  esac
  chmod 600 "$env_file"
  echo "$env_file already exists; validated cookie rotation secrets."
  exit 0
fi

umask 077
admin_password=$(openssl rand -base64 36 | tr -d '\n')
cookie_secret_current=$(cookie_secret)
cookie_secret_previous=$(cookie_secret)
postgres_password=$(openssl rand -hex 32)

{
  printf 'HATCHET_ADMIN_EMAIL=%s\n' 'hatchet-admin@example.invalid'
  printf 'HATCHET_ADMIN_PASSWORD=%s\n' "$admin_password"
  printf 'HATCHET_COOKIE_SECRET_CURRENT=%s\n' "$cookie_secret_current"
  printf 'HATCHET_COOKIE_SECRET_PREVIOUS=%s\n' "$cookie_secret_previous"
  printf 'HATCHET_POSTGRES_PASSWORD=%s\n' "$postgres_password"
} > "$env_file"

chmod 600 "$env_file"
echo "Created $env_file with mode 0600."
