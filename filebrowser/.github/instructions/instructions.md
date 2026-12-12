---
applyTo: "filebrowser/**"
---
# File Browser instructions

File Browser is an archived, human-facing file-management application used to
browse `/opt`. It is not the engine for automated project implementation.
Long-running chat work belongs to Agent Framework and Ubuntu MCP.

Read:

- [`../../../docs/long-running-project-work.md`](../../../docs/long-running-project-work.md)
- [`../../README.md`](../../README.md)
- [`../../SECURITY.md`](../../SECURITY.md)

## Safety contract

- Keep deployment behind the established proxy and authentication boundary.
- Keep command execution disabled. Do not treat the vendored upstream project
  as maintained or security-supported.
- The authenticated service may access host-mounted `/opt`; preserve the
  narrowest practical scope and never expose it directly.
- Do not introduce feature work that turns File Browser into an agent execution
  backend. Use Ubuntu MCP for policy-controlled automated host tools.
- JWT/session limitations and upstream advisories remain active constraints;
  do not document logout or token rotation as revocation.

## Operations

Use the integrated stack or the local Compose file:

```bash
cd /opt/core-services
./scripts/stack start
cd filebrowser
docker compose config --quiet
docker compose ps
```

Changes to vendored upstream behavior require explicit compatibility,
security, and deployment review. Prefer replacement/hardening work over relying
on future upstream fixes.
