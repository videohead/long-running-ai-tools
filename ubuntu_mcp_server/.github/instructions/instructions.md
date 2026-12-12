---
applyTo: "ubuntu_mcp_server/**"
---
# Ubuntu MCP instructions

Ubuntu MCP is the host-capability boundary for long-running project sessions.
The chatbot and models do not receive direct host access through this service;
Agent Framework owns planning, tool selection, checkpointing, and verification.

Read:

- [`../../../docs/long-running-project-work.md`](../../../docs/long-running-project-work.md)
- [`../../../docs/tool-chain-logging.md`](../../../docs/tool-chain-logging.md)
- [`../../README.md`](../../README.md)
- [`../../SECURITY.md`](../../SECURITY.md)

## Security contract

- Treat the service as host-equivalent privilege. It mounts `/` read-write at
  `/host` and has the Docker socket.
- Preserve bearer authentication for `/mcp`. `/health` and `/policy` are
  read-only diagnostic exceptions, not proof that an operation is authorized.
- Validate paths, symlinks, command arguments, output limits, timeouts, Docker
  protection, and policy behavior at the tool boundary.
- Keep credentials in the shared read-only `MCP_BRIDGE_ENV_FILE`; never commit
  the key or log its value.
- Do not weaken allowlists to make a task pass. Add the narrowest justified
  capability and a permitted/denied regression test.

## Execution behavior

- Return explicit success or failure evidence from each tool. Do not let a
  model summary substitute for command status or filesystem inspection.
- External effects may already have occurred if the caller disconnects or the
  operation times out. Do not claim automatic rollback.
- Preserve unrelated host and worktree changes. Destructive paths and
  container operations must be scoped and protected.

## Validation

Use Docker only:

```bash
cd /opt/core-services
./scripts/stack start
cd ubuntu_mcp_server
docker compose config --quiet
docker compose run --rm --no-deps \
  -v "$PWD/test_policy_config.py:/app/test_policy_config.py:ro" \
  --entrypoint python ubuntu-mcp -m unittest -v test_policy_config
```

After a policy change, recreate the service and inspect the effective
`http://127.0.0.1:8001/policy` response.
