#!/bin/sh
# LiteLLM entrypoint wrapper.
#
# Loads provider credentials from the read-only mounted /opt/provider-keys
# directory (host: /opt/provider-keys) into the environment, then hands off to
# the stock image entrypoint (docker/prod_entrypoint.sh).
#
#   api.key  -> NVIDIA_INFERENCE_API_KEY   (NVIDIA Inference / NIM, sk-...)
#   hub.key  -> NGC_API_KEY                (NVIDIA NGC Hub, ihub_api...)
#
# Values are read at container start so the secrets never live in config.yaml
# or in a committed .env. A variable already present in the environment (e.g.
# from .env) is NOT overridden, so local/dev overrides still win.

set -eu

KEYS_DIR="${PROVIDER_KEYS_DIR:-/opt/provider-keys}"

# Read a single-line secret file, stripping all whitespace/newlines.
# Prints the value (empty if the file is missing/blank).
read_secret() {
    file="$1"
    if [ -f "$file" ] && [ -s "$file" ]; then
        tr -d '[:space:]' < "$file"
    fi
}

# set_if_unset VAR VALUE: export VAR=VALUE only if VAR is not already set.
# (POSIX sh has no indirect ${!var} expansion, so handle each var explicitly.)
set_if_unset() {
    _var="$1"
    _val="$2"
    case "$_var" in
        NVIDIA_INFERENCE_API_KEY)
            if [ -z "${NVIDIA_INFERENCE_API_KEY:-}" ]; then
                export NVIDIA_INFERENCE_API_KEY="$_val"
            fi
            ;;
        NGC_API_KEY)
            if [ -z "${NGC_API_KEY:-}" ]; then
                export NGC_API_KEY="$_val"
            fi
            ;;
        OPENAI_API_KEY)
            if [ -z "${OPENAI_API_KEY:-}" ]; then
                export OPENAI_API_KEY="$_val"
            fi
            ;;
        ELEVENLABS_API_KEY)
            if [ -z "${ELEVENLABS_API_KEY:-}" ]; then
                export ELEVENLABS_API_KEY="$_val"
            fi
            ;;
    esac
}

set_if_unset NVIDIA_INFERENCE_API_KEY "$(read_secret "$KEYS_DIR/api.key")"
set_if_unset NGC_API_KEY "$(read_secret "$KEYS_DIR/hub.key")"
# TTS providers (play-platform personas): drop openai.key / elevenlabs.key
# into /opt/provider-keys and they load here. Missing files are fine; the
# corresponding LiteLLM models simply stay unauthenticated.
set_if_unset OPENAI_API_KEY "$(read_secret "$KEYS_DIR/openai.key")"
set_if_unset ELEVENLABS_API_KEY "$(read_secret "$KEYS_DIR/elevenlabs.key")"

# Log which keys were loaded (masked) so misconfiguration is obvious in
# `docker logs litellm`. Never print the values.
for v in NVIDIA_INFERENCE_API_KEY NGC_API_KEY OPENAI_API_KEY ELEVENLABS_API_KEY; do
    case "$v" in
        NVIDIA_INFERENCE_API_KEY) val="${NVIDIA_INFERENCE_API_KEY:-}" ;;
        NGC_API_KEY) val="${NGC_API_KEY:-}" ;;
        OPENAI_API_KEY) val="${OPENAI_API_KEY:-}" ;;
        ELEVENLABS_API_KEY) val="${ELEVENLABS_API_KEY:-}" ;;
    esac
    if [ -n "$val" ]; then
        echo "[entrypoint] $v loaded (len=${#val}, prefix=${val:0:6}...)"
    else
        echo "[entrypoint] NOTE: $v is NOT set"
    fi
done

exec docker/prod_entrypoint.sh "$@"
