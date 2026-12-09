"""Postgres backend used by the standalone session-store HTTP service.

Implements the MAF ``SessionStore`` interface against the ``agent_sessions``
table in the agent-vector-db Postgres instance. The model orchestrator talks
to the HTTP service instead of connecting to this backend directly.

The session state is stored as JSONB.  MAF ``Message`` objects are
serialized via their ``to_dict()`` method (or ``__dict__`` fallback)
so that the JSONB column can hold the full conversation history.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import psycopg2
import psycopg2.extras
from agent_framework import AgentSession, SessionStore

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Connection settings (from environment)
# ---------------------------------------------------------------------------

PG_HOST = os.environ.get("PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("PG_PORT", "5435"))
PG_DATABASE = os.environ.get("PG_DATABASE", "agent_vectors")
PG_USER = os.environ.get("PG_USER", "agent_vector_app")
PG_PASSWORD = os.environ.get("PG_PASSWORD", "")
PG_PASSWORD_FILE = os.environ.get("PG_PASSWORD_FILE")
if PG_PASSWORD_FILE:
    try:
        with open(PG_PASSWORD_FILE, encoding="utf-8") as password_file:
            PG_PASSWORD = password_file.read().strip()
    except OSError as exc:
        raise RuntimeError(f"Unable to read Postgres password file: {exc}") from exc

_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{1,128}$")


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def _serialize_state(state: dict[str, Any]) -> dict[str, Any]:
    """Deep-serialize a session state dict for JSONB storage.

    MAF stores ``Message`` objects inside ``state["in_memory"]["messages"]``.
    These are not JSON-serializable by default.  We walk the dict and convert
    any object that has a ``to_dict()`` method (MAF Messages do) into a plain
    dict.
    """
    result: dict[str, Any] = {}
    for key, value in state.items():
        result[key] = _serialize_value(value)
    return result


def _serialize_value(value: Any) -> Any:
    """Recursively serialize a value for JSON storage."""
    if isinstance(value, dict):
        return {k: _serialize_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_value(item) for item in value]
    if hasattr(value, "to_dict"):
        try:
            return _serialize_value(value.to_dict())
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        try:
            return _serialize_value(dict(value.__dict__))
        except Exception:
            pass
    return value


def _deserialize_state(data: dict[str, Any]) -> dict[str, Any]:
    """Deserialize a JSONB state dict back into an MAF-compatible state.

    For now we return the dict as-is.  MAF's ``AgentSession`` accepts a
    plain dict for ``state``.  The ``Message`` objects inside
    ``state["in_memory"]["messages"]`` will be plain dicts, which MAF
    handles fine for read-back purposes (it only needs ``role`` and
    ``content``).
    """
    return data


# ---------------------------------------------------------------------------
# PostgresSessionStore
# ---------------------------------------------------------------------------

class PostgresSessionStore(SessionStore):
    """MAF ``SessionStore`` backed by a Postgres ``agent_sessions`` table.

    All methods are async-compatible (they use a synchronous psycopg2
    connection pool, but the MAF interface expects coroutines — we wrap
    the sync calls in ``asyncio.to_thread``).
    """

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        database: str | None = None,
        user: str | None = None,
        password: str | None = None,
    ) -> None:
        self._host = host or PG_HOST
        self._port = port or PG_PORT
        self._database = database or PG_DATABASE
        self._user = user or PG_USER
        self._password = password if password is not None else PG_PASSWORD
        self._conn: psycopg2.Connection | None = None
        logger.info(
            "PostgresSessionStore initialized",
            extra={"fields": {"host": self._host, "port": self._port, "db": self._database}},
        )

    # -- connection management -------------------------------------------

    def _connect(self) -> psycopg2.Connection:
        """Get (or create) the database connection."""
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(
                host=self._host,
                port=self._port,
                dbname=self._database,
                user=self._user,
                password=self._password,
            )
            logger.info("PostgresSessionStore connected", extra={"fields": {"db": self._database}})
        return self._conn

    def close(self) -> None:
        """Close the database connection."""
        if self._conn is not None and not self._conn.closed:
            self._conn.close()
            logger.info("PostgresSessionStore connection closed")
        self._conn = None

    # -- MAF SessionStore interface --------------------------------------

    async def get(self, session_id: str) -> AgentSession | None:
        """Load a session from Postgres.

        Returns ``None`` if the session does not exist.
        """
        import asyncio

        def _query() -> AgentSession | None:
            conn = self._connect()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT session_id, service_session_id, state FROM agent_sessions WHERE session_id = %s",
                    (session_id,),
                )
                row = cur.fetchone()
            if row is None:
                return None
            state = row["state"]
            if isinstance(state, str):
                state = json.loads(state)
            session = AgentSession(
                session_id=row["session_id"],
                service_session_id=row.get("service_session_id"),
            )
            session.state = _deserialize_state(state)
            return session

        return await asyncio.to_thread(_query)

    async def set(self, session_id: str, session: AgentSession) -> None:
        """Persist a session to Postgres (upsert)."""
        import asyncio

        def _upsert() -> None:
            conn = self._connect()
            state = _serialize_state(session.state)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO agent_sessions (session_id, service_session_id, state, updated_at)
                    VALUES (%s, %s, %s, now())
                    ON CONFLICT (session_id)
                    DO UPDATE SET
                        service_session_id = EXCLUDED.service_session_id,
                        state = EXCLUDED.state,
                        updated_at = now()
                    """,
                    (
                        session_id,
                        session.service_session_id,
                        json.dumps(state),
                    ),
                )
            conn.commit()

        await asyncio.to_thread(_upsert)

    async def delete(self, session_id: str) -> None:
        """Delete a session from Postgres."""
        import asyncio

        def _delete() -> None:
            conn = self._connect()
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM agent_sessions WHERE session_id = %s",
                    (session_id,),
                )
            conn.commit()

        await asyncio.to_thread(_delete)

    async def validate_session_id(self, session_id: str) -> None:
        """Validate that a session ID is safe to use as a key."""
        if not _SESSION_ID_RE.match(session_id):
            raise ValueError(
                f"Invalid session ID: {session_id!r}. "
                "Must match ^[a-zA-Z0-9._-]{1,128}$"
            )

    # -- extended API (beyond MAF base) ----------------------------------

    async def get_meta(self, session_id: str) -> dict[str, Any] | None:
        """Return session metadata (created_at, updated_at, message count)."""
        import asyncio

        def _query() -> dict[str, Any] | None:
            conn = self._connect()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT session_id, service_session_id, created_at, updated_at,
                           jsonb_array_length(COALESCE(state->'in_memory'->'messages', '[]'::jsonb)) AS message_count
                    FROM agent_sessions
                    WHERE session_id = %s
                    """,
                    (session_id,),
                )
                row = cur.fetchone()
            if row is None:
                return None
            return {
                "session_id": row["session_id"],
                "service_session_id": row.get("service_session_id"),
                "created_at": str(row["created_at"]),
                "updated_at": str(row["updated_at"]),
                "message_count": row["message_count"],
            }

        return await asyncio.to_thread(_query)

    async def list_sessions(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        """List recent sessions (most recently updated first)."""
        import asyncio

        def _query() -> list[dict[str, Any]]:
            conn = self._connect()
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT session_id, service_session_id, created_at, updated_at,
                           jsonb_array_length(COALESCE(state->'in_memory'->'messages', '[]'::jsonb)) AS message_count
                    FROM agent_sessions
                    ORDER BY updated_at DESC
                    LIMIT %s
                    OFFSET %s
                    """,
                    (limit, offset),
                )
                rows = cur.fetchall()
            return [
                {
                    "session_id": r["session_id"],
                    "service_session_id": r.get("service_session_id"),
                    "created_at": str(r["created_at"]),
                    "updated_at": str(r["updated_at"]),
                    "message_count": r["message_count"],
                }
                for r in rows
            ]

        return await asyncio.to_thread(_query)

    async def count_sessions(self) -> int:
        """Return the number of persisted sessions."""
        import asyncio

        def _query() -> int:
            conn = self._connect()
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM agent_sessions")
                row = cur.fetchone()
            return int(row[0])

        return await asyncio.to_thread(_query)
