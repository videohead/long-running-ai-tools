# Hatchet Control Plane

This project is the durable work supervisor for long-running operator project
sessions. It owns queue admission, worker assignment, attempts, reassignment,
run history, and authoritative terminal state. It does not plan or execute a
project task itself; Task Platform workers supervise Agent Framework or an
allowlisted graph.

The root `/opt/core-services/scripts/stack` manages this project together with
the rest of Core Services; this control script remains useful for focused
maintenance.

See
[`../docs/long-running-project-work.md`](../docs/long-running-project-work.md)
and [`../docs/agent-task-routing.md`](../docs/agent-task-routing.md) for the
complete session path.

## Isolation

- Compose project: `hatchet-control`
- Dashboard/API: `http://127.0.0.1:18888`
- Worker gRPC: `127.0.0.1:17077`
- Dedicated PostgreSQL and Hatchet configuration volumes
- Generated administrator, cookie, and database secrets in ignored `.env`
- Signup, invites, tenant creation, and automatic email verification disabled

The Hatchet image is pinned to the ARM64 manifest for release `v0.123.4`.

## Lifecycle

```sh
./scripts/control start
./scripts/control status
./scripts/control logs
./scripts/control stop
```

For integrated lifecycle management use:

```sh
/opt/core-services/scripts/stack start
/opt/core-services/scripts/stack status
/opt/core-services/scripts/stack stop
```

`down` removes containers and the private network but preserves named volumes.
Do not use `docker compose down -v` unless the test run history is intentionally
being discarded.

## Initial access

The seeded administrator email is stored in `.env`. Read the generated password
locally from that file and sign in through the loopback-only dashboard. Create
separate capability-scoped tokens for the test worker and task client; never
reuse the administrator session as a service credential.

Provision the proof-of-concept service tokens once with:

```sh
./scripts/provision-task-platform.sh
```

The script creates a `worker` token and a separate run trigger/read/manage token
in `/opt/core-services/task-platform/.env.hatchet`. Existing token files are
never overwritten.