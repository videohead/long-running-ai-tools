"""HTTP client used by agent runs to retrieve session-scoped memories."""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)

MAX_MEMORY_QUERY_CHARS = 4_000


class MemoryServiceClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("MEMORY_SERVICE_URL", "http://127.0.0.1:8003")
        ).rstrip("/")
        self.timeout = timeout

    async def query(self, session_id: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
        if len(query) > MAX_MEMORY_QUERY_CHARS:
            logger.info(
                "Memory search query shortened",
                extra={
                    "fields": {
                        "session_id": session_id,
                        "original_chars": len(query),
                        "query_chars": MAX_MEMORY_QUERY_CHARS,
                    }
                },
            )
            query = query[:MAX_MEMORY_QUERY_CHARS]
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
                response = await client.post(
                    "/memory/query",
                    json={"session_id": session_id, "query": query, "limit": limit},
                )
                response.raise_for_status()
            memories = response.json().get("memories")
            if not isinstance(memories, list):
                raise ValueError("Memory service response is missing a memories list.")
            return memories
        except (httpx.HTTPError, ValueError) as exc:
            logger.error(
                "Memory query failed",
                extra={"fields": {"session_id": session_id, "error": f"{type(exc).__name__}: {exc}"}},
            )
            raise RuntimeError(f"Memory service query failed: {type(exc).__name__}: {exc}") from exc

    async def store(
        self,
        session_id: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
                response = await client.post(
                    "/memory",
                    json={"session_id": session_id, "content": content, "metadata": metadata or {}},
                )
                response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            logger.error(
                "Memory write failed",
                extra={"fields": {"session_id": session_id, "error": f"{type(exc).__name__}: {exc}"}},
            )
            raise RuntimeError(f"Memory service write failed: {type(exc).__name__}: {exc}") from exc
