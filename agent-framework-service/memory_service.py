"""HTTP memory API backed by pgvector and local FastEmbed embeddings."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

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


class QueryMemoryRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    query: str = Field(..., min_length=1, max_length=4_000)
    limit: int = Field(default=5, ge=1, le=20)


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
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS agent_memories_session_created_idx "
            "ON agent_memories (session_id, created_at DESC)"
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
    vector = _vector_literal(await _embed(request.content))
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO agent_memories (session_id, content, metadata, embedding)
                VALUES (%s, %s, %s::jsonb, %s::vector)
                RETURNING memory_id, created_at
                """,
                (request.session_id, request.content, json.dumps(request.metadata), vector),
            )
            memory_id, created_at = cursor.fetchone()
    except Exception as exc:
        logger.exception("Memory write failed")
        raise HTTPException(status_code=503, detail=f"Memory store unavailable: {type(exc).__name__}") from exc
    return {
        "memory_id": memory_id,
        "session_id": request.session_id,
        "created_at": created_at.isoformat(),
    }


@app.post("/memory/query")
async def query_memory(request: QueryMemoryRequest) -> dict[str, Any]:
    vector = _vector_literal(await _embed(request.query, is_query=True))
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT memory_id, content, metadata, created_at,
                       1 - (embedding <=> %s::vector) AS similarity
                FROM agent_memories
                WHERE session_id = %s
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                (vector, request.session_id, vector, request.limit),
            )
            rows = cursor.fetchall()
    except Exception as exc:
        logger.exception("Memory query failed")
        raise HTTPException(status_code=503, detail=f"Memory query unavailable: {type(exc).__name__}") from exc
    return {
        "memories": [
            {
                "memory_id": row[0],
                "content": row[1],
                "metadata": row[2],
                "created_at": row[3].isoformat(),
                "similarity": float(row[4]),
            }
            for row in rows
        ]
    }


@app.get("/memory")
def list_memories(
    session_id: str = Query(..., min_length=1, max_length=128),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    try:
        _ensure_schema()
        with _database() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT memory_id, content, metadata, created_at
                FROM agent_memories
                WHERE session_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (session_id, limit),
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
