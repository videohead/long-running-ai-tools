# Provisioning a chatbot user end-to-end

A new chatbot account needs rows in **two separate Postgres databases**, with the
**same `id`** in both, or the first chat fails with a foreign-key violation.
There is currently **no self-serve "create an account" path** that does both —
`/api/register` is broken (see below). This document is the working recipe.

## Why two databases

| Role | Container | DB | Holds | Read by |
| --- | --- | --- | --- | --- |
| Auth | `chatbot-auth-db` (:5434) | `auth` | `User` (login, bcrypt password, `isAuthorized`) | `auth-fastapi` (:8002) — issues JWT |
| App | `litellm-db-1` (:5433) | `chatbot` | `User` + `Chat`, `Message_v2`, `Document`, `ChatMemory`, `Vote_v2` | chatbot web (`chatbot_app`) |

Both `User` tables have **identical columns**. The chat route inserts into the
app DB's `Chat` table with `userId` = the id from the **auth** JWT. The app DB
enforces `Chat_userId_fkey` against **its own** `User` table. So the id must
exist in the app DB or every chat insert fails:

```
insert or update on table "Chat" violates foreign key constraint "Chat_userId_fkey"
```

This is the exact error a brand-new user hits, and it surfaces in the UI as a
silent no-response (the assistant message never streams).

## Requirements for a working user

1. **Auth DB row** (`chatbot-auth-db` / `auth`): `email`, bcrypt-hashed
   `password`, `isAuthorized = true`. `id` defaults to `gen_random_uuid()` —
   capture it, you need the same value below.
2. **App DB row** (`litellm-db-1` / `chatbot`): **same `id`**, same `email`.
   `password` can be null here (the app DB never authenticates; auth does).
3. That's it. No entitlement/settings rows are required — chat works once both
   `User` rows exist.

## `/api/register` is broken

The auth service's registration endpoint 500s on an unquoted `isAuthorized` in
its INSERT. Until that is fixed, provision via the database directly (below).

## Working provisioning procedure (verified 2026-12-21)

Creates `smoke-test@playwright.com` / `SmokeTest123!` with a fixed id so both
rows match. Run from the host; no sudo needed.

```bash
# 1) Auth DB: create the login row and capture the generated id.
UID=$(docker exec chatbot-auth-fastapi-1 python - <<'PY'
import asyncio, uuid, main, bcrypt
async def go():
    pool = await main.get_pool()
    uid = str(uuid.uuid4())
    pw = bcrypt.hashpw(b"SmokeTest123!", bcrypt.gensalt()).decode()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "User" (id, email, password, "isAuthorized")'
            " VALUES ($1,$2,$3,true)"
            ' ON CONFLICT (email) DO UPDATE SET password=$3, "isAuthorized"=true',
            uid, "smoke-test@playwright.com", pw,
        )
    print(uid)
asyncio.run(go())
PY
)
echo "auth id: $UID"

# 2) App DB: insert the SAME id so Chat FK is satisfied.
docker exec litellm-db-1 psql -U chatbot_app -d chatbot \
  -c "INSERT INTO \"User\" (id, email) VALUES ('$UID','smoke-test@playwright.com') ON CONFLICT (id) DO NOTHING;"

# 3) Verify login returns a JWT.
curl -sS -X POST http://127.0.0.1:8002/api/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"smoke-test@playwright.com","password":"SmokeTest123!"}'
```

Step 3 should print `{"access_token":"...","token_type":"bearer"}` (HTTP 200).
If it prints `Incorrect email or password`, the auth row's password hash is
wrong. If login works but the first chat 500s on `Chat_userId_fkey`, the app-DB
row (step 2) is missing or has a different id.

## Verifying an existing user

```bash
# Auth DB
docker exec chatbot-auth-db psql -U auth_app -d auth \
  -t -c 'SELECT id, email, "isAuthorized" FROM "User" WHERE email=$$you@x.com$$;'
# App DB — id must match
docker exec litellm-db-1 psql -U chatbot_app -d chatbot \
  -t -c 'SELECT id, email FROM "User" WHERE email=$$you@x.com$$;'
```

## Known structural gaps (not yet fixed)

- **Two-DB sync is manual.** A user created in the auth DB does not appear in
  the app DB. The real fix is a single provisioning path (one "create account"
  action, or a trigger/sync job) that writes both rows atomically. Today there
  is none.
- **Tool access is not per-user.** MCP/tool capability is server-wide
  (bearer-key gated at the ubuntu-mcp / browser-mcp layer), not scoped by chatbot
  user. So "when new tools are added, add them to the auth" does not apply today
  — new MCP tools become available to the harness globally once the MCP server
  reloads and the agent-framework container restarts (it discovers tools at
  boot). If per-user tool authorization is wanted, that is a new feature: it
  would need a user→tool grant table and enforcement in the harness tool
  gateway, neither of which exists.

## Related

- Browser/E2E testing: use `https://videohead.duckdns.org` (Secure cookies), not
  `http://127.0.0.1:3000`. The production build disables the E2E dummy login, so
  tests need a real provisioned account like the one above.
- `tests/e2e/chat-smoke.test.ts` + `playwright.smoke.config.ts` drive this exact
  flow (login → send `@play-platform` → assert a streamed assistant response).
