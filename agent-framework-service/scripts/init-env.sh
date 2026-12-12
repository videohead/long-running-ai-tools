#!/bin/sh
# Provision the MCP bridge API key on the host, preserving any existing key.
#
# Mirrors task-platform/scripts/init-env.sh: the secret is a 0600 file in the
# project directory, bind-mounted read-only into the services that need it.
# Nothing in the container stack needs root to create it.
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
key_file="$project_dir/.env.mcp-bridge"

# Test -L before -e: a dangling symlink fails -e, and writing to it would
# create the attacker-chosen target. This matches the O_NOFOLLOW guarantee of
# the container-based provisioner this script replaced.
if [ -L "$key_file" ]; then
  echo "MCP bridge key path is not a regular file: $key_file" >&2
  exit 1
fi

if [ -e "$key_file" ]; then
  if [ ! -f "$key_file" ]; then
    echo "MCP bridge key path is not a regular file: $key_file" >&2
    exit 1
  fi
  if ! grep -q '^MCP_BRIDGE_API_KEY=.\{32,\}$' "$key_file"; then
    echo "$key_file exists but has no usable MCP_BRIDGE_API_KEY." >&2
    echo "Remove it to generate a new key, then restart agent-framework-mcp." >&2
    exit 1
  fi
  chmod 600 "$key_file"
  echo "$key_file already exists; preserved the current key."
  exit 0
fi

umask 077
printf 'MCP_BRIDGE_API_KEY=%s\n' "$(openssl rand -hex 32)" > "$key_file"
chmod 600 "$key_file"
echo "Created $key_file with mode 0600."
