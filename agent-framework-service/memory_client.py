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

    async def query(
        self,
        session_id: str,
        query: str,
        limit: int = 5,
        *,
        subject_id: str = "",
        scopes: list[dict[str, str]] | None = None,
        memory_types: list[str] | None = None,
        current_revision: str = "",
        include_revisioned_without_current: bool = False,
        max_age_days: int | None = None,
        min_similarity: float = 0.25,
    ) -> list[dict[str, Any]]:
        result = await self.query_with_metadata(
            session_id,
            query,
            limit,
            subject_id=subject_id,
            scopes=scopes,
            memory_types=memory_types,
            current_revision=current_revision,
            include_revisioned_without_current=include_revisioned_without_current,
            max_age_days=max_age_days,
            min_similarity=min_similarity,
        )
        memories = result.get("memories")
        if not isinstance(memories, list):
            raise RuntimeError("Memory service response is missing a memories list.")
        return memories

    async def query_with_metadata(
        self,
        session_id: str,
        query: str,
        limit: int = 5,
        *,
        subject_id: str = "",
        scopes: list[dict[str, str]] | None = None,
        memory_types: list[str] | None = None,
        current_revision: str = "",
        include_revisioned_without_current: bool = False,
        max_age_days: int | None = None,
        min_similarity: float = 0.25,
    ) -> dict[str, Any]:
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
                    json={
                        "session_id": session_id,
                        "query": query,
                        "limit": limit,
                        "subject_id": subject_id,
                        "scopes": scopes or [],
                        "memory_types": memory_types or [],
                        "current_revision": current_revision,
                        "include_revisioned_without_current": include_revisioned_without_current,
                        "max_age_days": max_age_days,
                        "min_similarity": min_similarity,
                    },
                )
                response.raise_for_status()
            result = response.json()
            memories = result.get("memories")
            if not isinstance(memories, list):
                raise ValueError("Memory service response is missing a memories list.")
            return result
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
        *,
        subject_id: str = "",
        scope_type: str = "session",
        scope_id: str = "",
        memory_type: str = "note",
        source_uri: str = "",
        source_revision: str = "",
        confidence: float = 1.0,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
                response = await client.post(
                    "/memory",
                    json={
                        "session_id": session_id,
                        "content": content,
                        "metadata": metadata or {},
                        "subject_id": subject_id,
                        "scope_type": scope_type,
                        "scope_id": scope_id,
                        "memory_type": memory_type,
                        "source_uri": source_uri,
                        "source_revision": source_revision,
                        "confidence": confidence,
                        "expires_at": expires_at,
                    },
                )
                response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            logger.error(
                "Memory write failed",
                extra={"fields": {"session_id": session_id, "error": f"{type(exc).__name__}: {exc}"}},
            )
            raise RuntimeError(f"Memory service write failed: {type(exc).__name__}: {exc}") from exc

    async def purge(self, **filters: Any) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
                response = await client.post("/memory/purge", json=filters)
                response.raise_for_status()
            return response.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Memory purge failed: {type(exc).__name__}: {exc}") from exc
