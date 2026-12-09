"""
RemoteSessionStore
==================

A MAF-compatible ``SessionStore`` that delegates to the Session Store Service
over HTTP. This lets the model loop (MAF harness) use the external session
store without changing any MAF API calls.

Usage::

    from session_store_client import RemoteSessionStore
    store = RemoteSessionStore("http://127.0.0.1:8012")
    session = await store.get("abc123")
    await store.set("abc123", session)

The client translates between MAF ``AgentSession`` objects and the
Session Store Service's JSON API.
"""

from __future__ import annotations

import re
from typing import Any, Optional

import httpx

from agent_framework import AgentSession, SessionStore

METADATA_KEY = "_session_store_metadata"


class SessionStoreError(RuntimeError):
    """Raised when the durable session service cannot fulfill a request."""


def _serialize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _serialize_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_value(item) for item in value]
    if hasattr(value, "to_dict"):
        return _serialize_value(value.to_dict())
    if hasattr(value, "__dict__"):
        return _serialize_value(vars(value))
    return value


class RemoteSessionStore(SessionStore):
    """
    MAF SessionStore backed by the Session Store Service HTTP API.

    Implements the same async interface as ``FileSessionStore``:
    - ``get(session_id) -> AgentSession | None``
    - ``set(session_id, session) -> None``
    - ``delete(session_id) -> None``
    - ``validate_session_id(session_id) -> None``
    """

    def __init__(self, base_url: str, timeout: float = 10.0):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
            )
        return self._client

    async def close(self) -> None:
        """Close the underlying HTTP client. Call on shutdown."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # MAF SessionStore interface
    # ------------------------------------------------------------------

    async def get(self, session_id: str) -> AgentSession | None:
        """Load a session from the remote store. Returns None if not found."""
        await self.validate_session_id(session_id)
        client = await self._get_client()
        try:
            resp = await client.get(f"/sessions/{session_id}")
        except httpx.HTTPError as exc:
            raise SessionStoreError(f"Unable to load session {session_id}: {exc}") from exc

        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise SessionStoreError(self._response_error("get", session_id, resp))

        data = resp.json()
        return self._to_agent_session(data)

    async def set(self, session_id: str, session: AgentSession) -> None:
        """Create or update a session through the remote store."""
        await self.validate_session_id(session_id)
        client = await self._get_client()
        payload = self._from_agent_session(session)
        try:
            resp = await client.put(f"/sessions/{session_id}", json=payload)
        except httpx.HTTPError as exc:
            raise SessionStoreError(f"Unable to save session {session_id}: {exc}") from exc
        if resp.status_code not in (200, 201):
            raise SessionStoreError(self._response_error("set", session_id, resp))

    async def delete(self, session_id: str) -> None:
        """Delete a session from the remote store."""
        await self.validate_session_id(session_id)
        client = await self._get_client()
        try:
            resp = await client.delete(f"/sessions/{session_id}")
            if resp.status_code not in (204, 404):
                raise SessionStoreError(self._response_error("delete", session_id, resp))
        except httpx.HTTPError as exc:
            raise SessionStoreError(f"Unable to delete session {session_id}: {exc}") from exc

    async def validate_session_id(self, session_id: str) -> None:
        """Validate a session ID. Raises ValueError if invalid."""
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", session_id or ""):
            raise ValueError(f"Invalid session_id characters: {session_id!r}")

    @staticmethod
    def _response_error(operation: str, session_id: str, response: httpx.Response) -> str:
        detail = response.text[:200]
        return f"Session store {operation} failed for {session_id}: HTTP {response.status_code}: {detail}"

    # ------------------------------------------------------------------
    # Extended API (beyond MAF SessionStore)
    # ------------------------------------------------------------------

    async def get_meta(self, session_id: str) -> dict[str, Any] | None:
        """Get session metadata (turn count, token estimate)."""
        await self.validate_session_id(session_id)
        client = await self._get_client()
        try:
            resp = await client.get(f"/sessions/{session_id}/meta")
            if resp.status_code == 404:
                return None
            if resp.status_code != 200:
                raise SessionStoreError(self._response_error("get metadata", session_id, resp))
            return resp.json()
        except httpx.HTTPError as exc:
            raise SessionStoreError(f"Unable to load metadata for {session_id}: {exc}") from exc

    async def compact(self, session_id: str, keep_last_n: int = 4) -> dict[str, Any] | None:
        """Compact older turns into a summary."""
        await self.validate_session_id(session_id)
        client = await self._get_client()
        try:
            resp = await client.post(
                f"/sessions/{session_id}/compact",
                json={"keep_last_n": keep_last_n},
            )
            if resp.status_code != 200:
                raise SessionStoreError(self._response_error("compact", session_id, resp))
            return resp.json()
        except httpx.HTTPError as exc:
            raise SessionStoreError(f"Unable to compact session {session_id}: {exc}") from exc

    async def reset(self, session_id: str) -> dict[str, Any] | None:
        """Reset the conversation (clear messages, keep session)."""
        await self.validate_session_id(session_id)
        client = await self._get_client()
        try:
            resp = await client.post(f"/sessions/{session_id}/reset")
            if resp.status_code != 200:
                raise SessionStoreError(self._response_error("reset", session_id, resp))
            return resp.json()
        except httpx.HTTPError as exc:
            raise SessionStoreError(f"Unable to reset session {session_id}: {exc}") from exc

    async def list_sessions(self, offset: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        """List sessions with pagination."""
        client = await self._get_client()
        try:
            resp = await client.get("/sessions", params={"offset": offset, "limit": limit})
            if resp.status_code != 200:
                raise SessionStoreError(self._response_error("list", "", resp))
            data = resp.json()
            return data.get("sessions", [])
        except httpx.HTTPError as exc:
            raise SessionStoreError(f"Unable to list sessions: {exc}") from exc

    # ------------------------------------------------------------------
    # Serialization helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _to_agent_session(data: dict[str, Any]) -> AgentSession:
        """Convert a session-store JSON response to an AgentSession."""
        session = AgentSession(
            session_id=data.get("session_id"),
            service_session_id=data.get("service_session_id"),
        )
        state = data.get("state", {})
        if state:
            session.state.update(state)
        if data.get("metadata"):
            session.state[METADATA_KEY] = data["metadata"]
        return session

    @staticmethod
    def _from_agent_session(session: AgentSession) -> dict[str, Any]:
        """Convert an AgentSession to a session-store JSON payload."""
        return {
            "state": {
                key: _serialize_value(value)
                for key, value in session.state.items()
                if key != METADATA_KEY
            },
        }
