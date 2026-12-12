# Ubuntu MCP Server

This service is the policy-controlled host capability provider for Core
Services. It allows Agent Framework to read and modify project files, execute
approved commands, inspect the host, and use Docker as part of a long-running
project-work session.

It is an execution boundary, not an autonomous agent. The chatbot cannot call
it directly. Agent Framework owns planning and verification, then invokes this
MCP server with the configured tools and constraints.

## Security model

The container mounts the host root read-write at `/host` and mounts the Docker
socket. Despite the container boundary, this service must be treated as
host-equivalent privilege.

Primary controls are:

- bearer authentication on the `/mcp` transport;
- a read-only effective policy at [`server/policy.json`](server/policy.json);
- path and symlink validation;
- command allowlists, denylists, timeouts, and output limits;
- protected-container rules for Docker actions;
- structured action logging;
- loopback-only port publication.

`/health` and `/policy` remain unauthenticated for local diagnostics. They must
not be used as evidence that an MCP command is authorized.

Changing or bypassing the policy can compromise the host. Review the current
policy with:

```bash
curl -fsS http://127.0.0.1:8001/policy | jq
```

## Deployment

Use Docker only. Prefer the integrated stack:

```bash
cd /opt/core-services
./scripts/stack start
./scripts/stack status
```

Focused lifecycle:

```bash
cd /opt/core-services/ubuntu_mcp_server
docker compose up -d --build
docker compose logs -f ubuntu-mcp
docker compose down
```

The service publishes loopback port `8001`. Its shared MCP bearer key is
provided from
`agent-framework-service/.env.mcp-bridge` through a read-only bind mount and
`MCP_BRIDGE_ENV_FILE`.

The Compose project also mounts:

- `/host` as the read-write host filesystem;
- `/var/run/docker.sock` for approved Docker commands;
- `ubuntu-mcp-data` for service-owned state;
- `server/` and the local virtual environment as read-only runtime inputs.

## Available capabilities

The deployed MCP tool inventory is defined in the service implementation. At a
high level it includes:

- file and directory inspection, creation, and modification;
- command execution subject to the active policy;
- system and disk information;
- approved package inspection and operations;
- Docker inspection and container/image actions;
- bounded background-job management;
- policy and health inspection.

Agent Framework exposes these tools only to the implementation stage. The
planner and evaluator remain tool-free so planning and verification do not
silently mutate the host.

## Project-work behavior

Before implementation work, Agent Framework resolves the project's canonical
path and instruction files. Tool commands should use that root, preserve
unrelated changes, and run the project's documented validation strategy.

Long-running requests are checkpointed outside the MCP server. If the agent
process, chat connection, or model call is interrupted, tool effects already
completed by the MCP service do not automatically roll back. A retry must
inspect the project and task session first.

Do not infer:

- from an accepted MCP call that every requested change completed;
- from a command's model summary that the command exited successfully;
- from a transient connection failure that the original tool call had no
  external effect.

See [`../docs/long-running-project-work.md`](../docs/long-running-project-work.md)
for the session completion contract.

## Policy changes

Policy is loaded from `server/policy.json`. Keep changes narrow and test them
against the actual container deployment:

```bash
cd /opt/core-services/ubuntu_mcp_server
docker compose run --rm --no-deps \
  -v "$PWD/test_policy_config.py:/app/test_policy_config.py:ro" \
  --entrypoint python ubuntu-mcp -m unittest -v test_policy_config
```

After changing an allowlist or container protection rule, rebuild and recreate
the service, inspect `/policy`, and run a focused permitted and denied probe.
Never weaken a rule solely to make a task pass.

## Logs and troubleshooting

```bash
docker compose logs --since=30m ubuntu-mcp
curl -fsS http://127.0.0.1:8001/health
curl -fsS http://127.0.0.1:8001/policy | jq
cd /opt/core-services && ./scripts/stack trace RUN_ID
```

For shared-key rotation and MCP troubleshooting, use
[`../docs/tool-chain-logging.md`](../docs/tool-chain-logging.md) and
[`../docs/new-architecture.md`](../docs/new-architecture.md).

[`SECURITY.md`](SECURITY.md) contains the original service security guidance;
the deployed policy, Compose mounts, and repository architecture summary take
precedence when they differ.
