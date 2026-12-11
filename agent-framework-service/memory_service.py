"""HTTP memory API backed by pgvector and local FastEmbed embeddings."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg2
from fastembed import TextEmbedding
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

logger = logging.getLogger("agent-memory")

PG_HOST = os.environ.get("PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("PG_PORT", "5435"))
PG_DATABASE = os.environ.get("PG_DATABASE", "agent_vectors")
PG_USER = os.environ.get("PG_USER", "agent_vector_app")
PG_PASSWORD = os.environ.get("PG_PASSWORD", "")
PG_PASSWORD_FILE = os.environ.get("PG_PASSWORD_FILE", "")
EMBEDDING_MODEL = os.environ.get("MEMORY_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
EMBEDDING_DIMENSIONS = int(os.environ.get("MEMORY_EMBEDDING_DIMENSIONS", "384"))
EMBEDDING_CACHE_DIR = os.environ.get("MEMORY_EMBEDDING_CACHE_DIR", "/var/cache/fastembed")
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
_schema_ready = False

app = FastAPI(title="Agent Memory Service", version="1.0.0")


class StoreMemoryRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    content: str = Field(..., min_length=1, max_length=20_000)
    metadata: dict[str, Any] = Field(default_factory=dict)
    subject_id: str = Field(default="", max_length=128)
    scope_type: str = Field(default="session", pattern="^(user|project|session|task)$")
    scope_id: str = Field(default="", max_length=512)
    memory_type: str = Field(default="note", max_length=64)
    source_uri: str = Field(default="", max_length=2000)
    source_revision: str = Field(default="", max_length=128)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    expires_at: datetime | None = None


class QueryMemoryRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    query: str = Field(..., min_length=1, max_length=4_000)
    limit: int = Field(default=5, ge=1, le=20)
    subject_id: str = Field(default="", max_length=128)
    scopes: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    memory_types: list[str] = Field(default_factory=list, max_length=20)
    current_revision: str = Field(default="", max_length=128)
    include_revisionless: bool = True
    include_revisioned_without_current: bool = False
    max_age_days: int | None = Field(default=None, ge=1, le=3650)
    min_similarity: float = Field(default=0.25, ge=-1.0, le=1.0)


class PurgeMemoryRequest(BaseModel):
    subject_id: str = Field(default="", max_length=128)
    session_id: str = Field(default="", max_length=128)
    scope_type: str = Field(default="", max_length=32)
    scope_id: str = Field(default="", max_length=512)
    source_revision: str = Field(default="", max_length=128)
    older_than_days: int | None = Field(default=None, ge=1, le=3650)
    expired_only: bool = False
    superseded_only: bool = False
    dry_run: bool = True


def _password() -> str:
    if PG_PASSWORD:
        return PG_PASSWORD
    if PG_PASSWORD_FILE:
        try:
            return Path(PG_PASSWORD_FILE).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"Unable to read database password file: {exc}") from exc
    raise RuntimeError("Set PG_PASSWORD or PG_PASSWORD_FILE for the memory database.")


def _connect():
    return psycopg2.connect(
        host=PG_HOST,
        port=PG_PORT,
        dbname=PG_DATABASE,
        user=PG_USER,
        password=_password(),
    )


@contextmanager
def _database():
    connection = _connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _ensure_schema() -> None:
    global _schema_ready
    if _schema_ready:
        return
    if not 1 <= EMBEDDING_DIMENSIONS <= 8192:
        raise RuntimeError("MEMORY_EMBEDDING_DIMENSIONS must be between 1 and 8192.")
    with _database() as connection, connection.cursor() as cursor:
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cursor.execute(
            f"""
            CREATE TABLE IF NOT EXISTS agent_memories (
                memory_id BIGSERIAL PRIMARY KEY,
                session_id VARCHAR(128) NOT NULL,
                content TEXT NOT NULL,
                metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                embedding VECTOR({EMBEDDING_DIMENSIONS}) NOT NULL,
                subject_id VARCHAR(128) NOT NULL DEFAULT '',
                scope_type VARCHAR(32) NOT NULL DEFAULT 'session',
                scope_id VARCHAR(512) NOT NULL DEFAULT '',
                memory_type VARCHAR(64) NOT NULL DEFAULT 'note',
                source_uri TEXT NOT NULL DEFAULT '',
                source_revision VARCHAR(128) NOT NULL DEFAULT '',
                confidence REAL NOT NULL DEFAULT 1.0,
                expires_at TIMESTAMPTZ,
                superseded_at TIMESTAMPTZ,
                content_hash VARCHAR(64) NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        migrations = {
            "subject_id": "VARCHAR(128) NOT NULL DEFAULT ''",
            "scope_type": "VARCHAR(32) NOT NULL DEFAULT 'session'",
            "scope_id": "VARCHAR(512) NOT NULL DEFAULT ''",
            "memory_type": "VARCHAR(64) NOT NULL DEFAULT 'note'",
            "source_uri": "TEXT NOT NULL DEFAULT ''",
            "source_revision": "VARCHAR(128) NOT NULL DEFAULT ''",
            "confidence": "REAL NOT NULL DEFAULT 1.0",
            "expires_at": "TIMESTAMPTZ",
            "superseded_at": "TIMESTAMPTZ",
            "content_hash": "VARCHAR(64) NOT NULL DEFAULT ''",
        }
        for column, definition in migrations.items():
            cursor.execute(
                f"ALTER TABLE agent_memories ADD COLUMN IF NOT EXISTS {column} {definition}"
            )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS agent_memories_session_created_idx "
            "ON agent_memories (session_id, created_at DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS agent_memories_scope_created_idx "
            "ON agent_memories (subject_id, scope_type, scope_id, created_at DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS agent_memories_expiry_idx "
            "ON agent_memories (expires_at) WHERE expires_at IS NOT NULL"
        )
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS agent_memories_active_hash_idx "
            "ON agent_memories (content_hash) "
            "WHERE content_hash <> '' AND superseded_at IS NULL"
        )
    _schema_ready = True


@lru_cache(maxsize=1)
def _embedding_model() -> TextEmbedding:
    return TextEmbedding(model_name=EMBEDDING_MODEL, cache_dir=EMBEDDING_CACHE_DIR)


def _embed_sync(text: str, is_query: bool = False) -> list[float]:
    model_input = f"{QUERY_INSTRUCTION}{text}" if is_query else text
    try:
        embedding = next(_embedding_model().embed([model_input]))
        vector = [float(value) for value in embedding]
    except StopIteration as exc:
        raise RuntimeError("The local embedding model returned no vector.") from exc
    if len(vector) != EMBEDDING_DIMENSIONS:
        raise RuntimeError(
            f"Embedding dimension mismatch: configured {EMBEDDING_DIMENSIONS}, "
            f"model returned {len(vector)}."
        )
    return vector


async def _embed(text: str, is_query: bool = False) -> list[float]:
    try:
        return await asyncio.to_thread(_embed_sync, text, is_query)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.exception("Local embedding request failed")
        raise HTTPException(
            status_code=503,
            detail=f"Local embedding model unavailable: {type(exc).__name__}",
        ) from exc


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(format(value, ".9g") for value in vector) + "]"


@app.get("/health")
def health() -> dict[str, Any]:
    try:
        _ensure_schema()
        vector = _embed_sync("agent memory readiness check")
    except (OSError, RuntimeError, ValueError, psycopg2.Error) as exc:
        logger.exception("Memory service readiness check failed")
        raise HTTPException(
            status_code=503,
            detail=f"Memory service dependency unavailable: {type(exc).__name__}",
        ) from exc
    return {
        "status": "ok",
        "service": "agent-memory",
        "embedding_model": EMBEDDING_MODEL,
        "embedding_dimensions": len(vector),
    }


@app.post("/memory", status_code=201)
async def store_memory(request: StoreMemoryRequest) -> dict[str, Any]:
    started = time.monotonic()
    vector = _vector_literal(await _embed(request.content))
    scope_id = request.scope_id or request.session_id
    content_hash = hashlib.sha256(
        "\0".join(
            (
                request.subject_id,
                request.scope_type,
                scope_id,
                request.memory_type,
                request.source_revision,
                request.content.strip(),
            )
        ).encode("utf-8")
    ).hexdigest()
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO agent_memories (
                    session_id, content, metadata, embedding, subject_id,
                    scope_type, scope_id, memory_type, source_uri,
                    source_revision, confidence, expires_at, content_hash
                )
                VALUES (%s, %s, %s::jsonb, %s::vector, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (content_hash) WHERE content_hash <> '' AND superseded_at IS NULL
                DO UPDATE SET
                    expires_at = GREATEST(agent_memories.expires_at, EXCLUDED.expires_at),
                    metadata = EXCLUDED.metadata
                RETURNING memory_id, created_at
                """,
                (
                    request.session_id,
                    request.content,
                    json.dumps(request.metadata),
                    vector,
                    request.subject_id,
                    request.scope_type,
                    scope_id,
                    request.memory_type,
                    request.source_uri,
                    request.source_revision,
                    request.confidence,
                    request.expires_at,
                    content_hash,
                ),
            )
            memory_id, created_at = cursor.fetchone()
    except Exception as exc:
        logger.exception("Memory write failed")
        raise HTTPException(status_code=503, detail=f"Memory store unavailable: {type(exc).__name__}") from exc
    result = {
        "memory_id": memory_id,
        "session_id": request.session_id,
        "scope_type": request.scope_type,
        "scope_id": scope_id,
        "content_hash": content_hash,
        "created_at": created_at.isoformat(),
    }
    logger.info(
        "memory.store",
        extra={"fields": {
            "memory_id": memory_id,
            "session_id": request.session_id,
            "subject_id": request.subject_id,
            "scope_type": request.scope_type,
            "scope_id": scope_id,
            "memory_type": request.memory_type,
            "source_revision": request.source_revision,
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        }},
    )
    return result


@app.post("/memory/query")
async def query_memory(request: QueryMemoryRequest) -> dict[str, Any]:
    started = time.monotonic()
    query_id = uuid4().hex
    vector = _vector_literal(await _embed(request.query, is_query=True))
    conditions = [
        "superseded_at IS NULL",
        "(expires_at IS NULL OR expires_at > now())",
    ]
    params: list[Any] = []
    if request.subject_id:
        conditions.append("subject_id = %s")
        params.append(request.subject_id)
    scope_pairs = [
        (scope.get("type", ""), scope.get("id", ""))
        for scope in request.scopes
        if scope.get("type") and scope.get("id")
    ]
    if scope_pairs:
        conditions.append(
            "(" + " OR ".join("(scope_type = %s AND scope_id = %s)" for _ in scope_pairs) + ")"
        )
        for scope_type, scope_id in scope_pairs:
            params.extend((scope_type, scope_id))
    else:
        conditions.append("session_id = %s")
        params.append(request.session_id)
    if request.memory_types:
        conditions.append("memory_type = ANY(%s)")
        params.append(request.memory_types)
    if request.current_revision:
        if request.include_revisionless:
            conditions.append("(source_revision = '' OR source_revision = %s)")
        else:
            conditions.append("source_revision = %s")
        params.append(request.current_revision)
    elif not request.include_revisioned_without_current:
        conditions.append("source_revision = ''")
    if request.max_age_days is not None:
        conditions.append("created_at >= now() - (%s * interval '1 day')")
        params.append(request.max_age_days)
    where_sql = " AND ".join(conditions)
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT memory_id, content, metadata, created_at,
                       subject_id, scope_type, scope_id, memory_type,
                       source_uri, source_revision, confidence, expires_at,
                       1 - (embedding <=> %s::vector) AS similarity
                FROM agent_memories
                WHERE {where_sql}
                  AND 1 - (embedding <=> %s::vector) >= %s
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                (vector, *params, vector, request.min_similarity, vector, request.limit),
            )
            rows = cursor.fetchall()
    except Exception as exc:
        logger.exception("Memory query failed")
        raise HTTPException(status_code=503, detail=f"Memory query unavailable: {type(exc).__name__}") from exc
    memories = [
        {
            "memory_id": row[0],
            "content": row[1],
            "metadata": row[2],
            "created_at": row[3].isoformat(),
            "subject_id": row[4],
            "scope_type": row[5],
            "scope_id": row[6],
            "memory_type": row[7],
            "source_uri": row[8],
            "source_revision": row[9],
            "confidence": float(row[10]),
            "expires_at": row[11].isoformat() if row[11] else None,
            "similarity": float(row[12]),
        }
        for row in rows
    ]
    duration_ms = round((time.monotonic() - started) * 1000, 1)
    logger.info(
        "memory.query",
        extra={"fields": {
            "query_id": query_id,
            "session_id": request.session_id,
            "subject_id": request.subject_id,
            "scopes": request.scopes,
            "current_revision": request.current_revision,
            "include_revisioned_without_current": request.include_revisioned_without_current,
            "candidate_count": len(memories),
            "selected_memory_ids": [item["memory_id"] for item in memories],
            "duration_ms": duration_ms,
        }},
    )
    return {
        "query_id": query_id,
        "duration_ms": duration_ms,
        "filters": {
            "subject_id": request.subject_id,
            "scopes": request.scopes,
            "memory_types": request.memory_types,
            "current_revision": request.current_revision,
            "max_age_days": request.max_age_days,
            "min_similarity": request.min_similarity,
        },
        "memories": memories,
    }


@app.post("/memory/purge")
def purge_memories(request: PurgeMemoryRequest) -> dict[str, Any]:
    conditions = ["TRUE"]
    params: list[Any] = []
    for column, value in (
        ("subject_id", request.subject_id),
        ("session_id", request.session_id),
        ("scope_type", request.scope_type),
        ("scope_id", request.scope_id),
        ("source_revision", request.source_revision),
    ):
        if value:
            conditions.append(f"{column} = %s")
            params.append(value)
    if request.older_than_days is not None:
        conditions.append("created_at < now() - (%s * interval '1 day')")
        params.append(request.older_than_days)
    if request.expired_only:
        conditions.append("expires_at IS NOT NULL AND expires_at <= now()")
    if request.superseded_only:
        conditions.append("superseded_at IS NOT NULL")
    if len(conditions) == 1:
        raise HTTPException(status_code=400, detail="At least one purge filter is required.")
    where_sql = " AND ".join(conditions)
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT memory_id, subject_id, scope_type, scope_id, memory_type,
                       source_uri, source_revision, expires_at, superseded_at,
                       left(content, 200)
                FROM agent_memories
                WHERE {where_sql}
                ORDER BY memory_id
                LIMIT 1001
                """,
                params,
            )
            rows = cursor.fetchall()
            if len(rows) > 1000:
                raise HTTPException(
                    status_code=409,
                    detail="Purge matches more than 1000 memories; narrow the filters.",
                )
            matches = [
                {
                    "memory_id": row[0],
                    "subject_id": row[1],
                    "scope_type": row[2],
                    "scope_id": row[3],
                    "memory_type": row[4],
                    "source_uri": row[5],
                    "source_revision": row[6],
                    "expires_at": row[7].isoformat() if row[7] else None,
                    "superseded_at": row[8].isoformat() if row[8] else None,
                    "content_preview": row[9],
                }
                for row in rows
            ]
            memory_ids = [item["memory_id"] for item in matches]
            if not request.dry_run and memory_ids:
                cursor.execute("DELETE FROM agent_memories WHERE memory_id = ANY(%s)", (memory_ids,))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Memory purge failed")
        raise HTTPException(status_code=503, detail=f"Memory purge unavailable: {type(exc).__name__}") from exc
    logger.info(
        "memory.purge",
        extra={"fields": {
            "dry_run": request.dry_run,
            "matched_count": len(memory_ids),
            "memory_ids": memory_ids,
            "subject_id": request.subject_id,
            "scope_type": request.scope_type,
            "scope_id": request.scope_id,
        }},
    )
    return {
        "dry_run": request.dry_run,
        "matched_count": len(memory_ids),
        "deleted_count": 0 if request.dry_run else len(memory_ids),
        "memory_ids": memory_ids,
        "matches": matches,
    }


@app.get("/memory")
def list_memories(
    session_id: str = Query(default="", max_length=128),
    subject_id: str = Query(default="", max_length=128),
    scope_type: str = Query(default="", max_length=32),
    scope_id: str = Query(default="", max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    conditions = ["TRUE"]
    params: list[Any] = []
    for column, value in (
        ("session_id", session_id),
        ("subject_id", subject_id),
        ("scope_type", scope_type),
        ("scope_id", scope_id),
    ):
        if value:
            conditions.append(f"{column} = %s")
            params.append(value)
    if len(conditions) == 1:
        raise HTTPException(status_code=400, detail="At least one memory scope filter is required.")
    where_sql = " AND ".join(conditions)
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                  SELECT memory_id, content, metadata, created_at, subject_id,
                      scope_type, scope_id, memory_type, source_uri,
                      source_revision, confidence, expires_at, superseded_at
                FROM agent_memories
                  WHERE {where_sql}
                ORDER BY created_at DESC
                LIMIT %s
                  """.format(where_sql=where_sql),
                  (*params, limit),
            )
            rows = cursor.fetchall()
    except Exception as exc:
        logger.exception("Memory listing failed")
        raise HTTPException(status_code=503, detail=f"Memory list unavailable: {type(exc).__name__}") from exc
    return {
        "memories": [
            {
                "memory_id": row[0],
                "content": row[1],
                "metadata": row[2],
                "created_at": row[3].isoformat(),
                "subject_id": row[4],
                "scope_type": row[5],
                "scope_id": row[6],
                "memory_type": row[7],
                "source_uri": row[8],
                "source_revision": row[9],
                "confidence": float(row[10]),
                "expires_at": row[11].isoformat() if row[11] else None,
                "superseded_at": row[12].isoformat() if row[12] else None,
            }
            for row in rows
        ]
    }


@app.delete("/memory/{memory_id}")
def delete_memory(memory_id: int, session_id: str = Query(..., min_length=1, max_length=128)) -> dict[str, bool]:
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM agent_memories WHERE memory_id = %s AND session_id = %s",
                (memory_id, session_id),
            )
            deleted = cursor.rowcount == 1
    except Exception as exc:
        logger.exception("Memory delete failed")
        raise HTTPException(status_code=503, detail=f"Memory delete unavailable: {type(exc).__name__}") from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return {"deleted": True}
