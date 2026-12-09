"""HTTP API for durable sessions backed by the existing Postgres session table."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from contextlib import asynccontextmanager
from typing import Any

from agent_framework import AgentSession
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from postgres_store import PostgresSessionStore

logger = logging.getLogger("session-service")
session_store = PostgresSessionStore()
METADATA_KEY = "_session_store_metadata"


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        yield
    finally:
        await asyncio.to_thread(session_store.close)


app = FastAPI(title="Session Store Service", version="2.0.0", lifespan=lifespan)


class CreateSessionRequest(BaseModel):
    session_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AppendMessageRequest(BaseModel):
    role: str
    content: Any
    metadata: dict[str, Any] = Field(default_factory=dict)


class CompactRequest(BaseModel):
    keep_last_n: int = Field(default=4, ge=1, le=50)


def _validate_session_id(session_id: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id):
        raise HTTPException(status_code=400, detail="Invalid session_id.")


def _messages(state: dict[str, Any]) -> list[dict[str, Any]]:
    in_memory = state.get("in_memory", {})
    messages = in_memory.get("messages", []) if isinstance(in_memory, dict) else []
    return messages if isinstance(messages, list) else []


def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
    total = 0
    for message in messages:
        content = message.get("content", message.get("text", ""))
        total += len(content) if isinstance(content, str) else len(str(content))
    return max(1, total // 4)


async def _load(session_id: str) -> AgentSession | None:
    _validate_session_id(session_id)
    await session_store.validate_session_id(session_id)
    return await session_store.get(session_id)


async def _session_response(session: AgentSession) -> dict[str, Any]:
    metadata = session.state.get(METADATA_KEY, {})
    visible_state = {key: value for key, value in session.state.items() if key != METADATA_KEY}
    meta = await session_store.get_meta(session.session_id)
    return {
        "session_id": session.session_id,
        "service_session_id": session.service_session_id,
        "state": visible_state,
        "metadata": metadata if isinstance(metadata, dict) else {},
        "created_at": meta.get("created_at") if meta else None,
        "updated_at": meta.get("updated_at") if meta else None,
    }


@app.get("/health")
async def health() -> dict[str, str]:
    await session_store.list_sessions(limit=1)
    return {"status": "ok", "service": "session-store", "backend": "postgres"}


@app.post("/sessions", status_code=201)
async def create_session(req: CreateSessionRequest) -> dict[str, Any]:
    session_id = req.session_id or str(uuid.uuid4())
    _validate_session_id(session_id)
    await session_store.validate_session_id(session_id)
    existing = await session_store.get(session_id)
    if existing is not None:
        return {"session_id": session_id, "created": False}
    session = AgentSession(session_id=session_id)
    session.state = {"in_memory": {"messages": []}, METADATA_KEY: req.metadata}
    await session_store.set(session_id, session)
    logger.info("Created session %s", session_id)
    return {"session_id": session_id, "created": True}


@app.get("/sessions")
async def list_sessions(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    sessions = await session_store.list_sessions(limit=limit, offset=offset)
    total = await session_store.count_sessions()
    return {"sessions": sessions, "total": total, "offset": offset, "limit": limit}


@app.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict[str, Any]:
    session = await _load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    return await _session_response(session)


@app.get("/sessions/{session_id}/meta")
async def get_session_meta(session_id: str) -> dict[str, Any]:
    session = await _load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    messages = _messages(session.state)
    meta = await session_store.get_meta(session_id)
    return {
        "session_id": session_id,
        "turn_count": sum(1 for message in messages if message.get("role") == "user"),
        "message_count": len(messages),
        "estimated_tokens": _estimate_tokens(messages),
        "created_at": meta.get("created_at") if meta else None,
        "updated_at": meta.get("updated_at") if meta else None,
    }


@app.put("/sessions/{session_id}")
async def update_session(session_id: str, body: dict[str, Any]) -> dict[str, Any]:
    _validate_session_id(session_id)
    await session_store.validate_session_id(session_id)
    current = await session_store.get(session_id)
    state = body.get("state", {})
    if not isinstance(state, dict):
        raise HTTPException(status_code=422, detail="Session state must be an object.")
    if "metadata" in body and not isinstance(body["metadata"], dict):
        raise HTTPException(status_code=422, detail="Session metadata must be an object.")
    if METADATA_KEY not in state:
        if "metadata" in body:
            state[METADATA_KEY] = body["metadata"]
        else:
            state[METADATA_KEY] = current.state.get(METADATA_KEY, {}) if current else {}
    session = AgentSession(
        session_id=session_id,
        service_session_id=body.get("service_session_id")
        or (current.service_session_id if current else None),
    )
    session.state = state
    await session_store.set(session_id, session)
    return await _session_response(session)


@app.post("/sessions/{session_id}/append")
async def append_message(
    session_id: str, req: AppendMessageRequest
) -> dict[str, Any]:
    session = await _load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    message: dict[str, Any] = {"role": req.role, "content": req.content}
    if req.metadata:
        message["metadata"] = req.metadata
    session.state.setdefault("in_memory", {"messages": []})
    _messages(session.state).append(message)
    await session_store.set(session_id, session)
    return await _session_response(session)


@app.post("/sessions/{session_id}/compact")
async def compact_session(
    session_id: str, req: CompactRequest
) -> dict[str, Any]:
    session = await _load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    messages = _messages(session.state)
    if len(messages) <= req.keep_last_n:
        return {
            "session_id": session_id,
            "turns_compacted": 0,
            "turns_kept": len(messages),
            "summary": "No compaction needed: message count below threshold.",
        }
    split_at = len(messages) - req.keep_last_n
    older, recent = messages[:split_at], messages[split_at:]
    snippets = [
        f"{message.get('role', 'message')}: "
        f"{str(message.get('content', message.get('text', '')))[:120]}"
        for message in older[-8:]
    ]
    summary = f"Summary of {len(older)} earlier messages:\n" + "\n".join(snippets)
    session.state.setdefault("archived_messages", []).extend(older)
    session.state.setdefault("in_memory", {})["messages"] = [
        {"role": "system", "content": summary, "metadata": {"compacted": True}},
        *recent,
    ]
    await session_store.set(session_id, session)
    return {
        "session_id": session_id,
        "turns_compacted": len(older),
        "turns_kept": len(recent),
        "summary": summary,
    }


@app.post("/sessions/{session_id}/reset")
async def reset_session(session_id: str) -> dict[str, Any]:
    session = await _load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    messages = _messages(session.state)
    cleared = len(messages)
    archived = session.state.setdefault("archived_messages", [])
    archived.extend(messages)
    stage_contexts = session.state.pop("_pipeline_stage_contexts", {})
    if isinstance(stage_contexts, dict):
        for stage_state in stage_contexts.values():
            if not isinstance(stage_state, dict):
                continue
            stage_archived = stage_state.get("archived_messages", [])
            if isinstance(stage_archived, list):
                archived.extend(stage_archived)
            stage_messages = _messages(stage_state)
            archived.extend(stage_messages)
            cleared += len(stage_messages)
    for key in list(session.state):
        if key not in {"archived_messages", METADATA_KEY}:
            session.state.pop(key)
    session.state["in_memory"] = {"messages": []}
    await session_store.set(session_id, session)
    logger.info("Reset session %s: archived %d messages", session_id, cleared)
    return {
        "session_id": session_id,
        "messages_cleared": cleared,
        "preserved_metadata": list(session.state.get(METADATA_KEY, {}).keys()),
    }


@app.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str) -> None:
    session = await _load(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    await session_store.delete(session_id)
