"""Authenticated streamable-HTTP transport for the agent-framework MCP tools."""

from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path

import httpx
import uvicorn
from dotenv import dotenv_values
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_bridge import (
    AF_BASE,
    agent_chat,
    agent_diagnostics,
    agent_new_session,
    agent_task_cancel,
    agent_task_resume,
    agent_task_status,
    agent_task_submit,
)

HOST = os.environ.get("MCP_BRIDGE_HOST", "0.0.0.0")
PORT = int(os.environ.get("MCP_BRIDGE_PORT", "8642"))
PUBLIC_PATHS = {"/health", "/ready"}
logger = logging.getLogger("mcp-http-bridge")


def validate_api_key(value: str | None) -> str:
    if value is None:
        raise RuntimeError("MCP_BRIDGE_API_KEY is missing")
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError("MCP_BRIDGE_API_KEY must contain only printable ASCII") from exc
    if len(encoded) < 32 or any(byte < 33 or byte > 126 for byte in encoded):
        raise RuntimeError(
            "MCP_BRIDGE_API_KEY must be at least 32 printable ASCII characters without spaces"
        )
    return value


def load_api_key_file(path: Path) -> str:
    if not path.is_file():
        raise RuntimeError(f"MCP bridge environment file does not exist: {path}")
    return validate_api_key(
        dotenv_values(path, interpolate=False).get("MCP_BRIDGE_API_KEY")
    )


def load_api_key() -> str:
    env_file = os.environ.get("MCP_BRIDGE_ENV_FILE")
    env_key = os.environ.get("MCP_BRIDGE_API_KEY")
    if env_file and env_key is not None:
        raise RuntimeError("Set MCP_BRIDGE_ENV_FILE or MCP_BRIDGE_API_KEY, not both")
    if env_file:
        return load_api_key_file(Path(env_file))
    return validate_api_key(env_key)


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp, api_key: str) -> None:
        self.app = app
        self.api_key = validate_api_key(api_key).encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope["path"] in PUBLIC_PATHS and scope["method"] in {"GET", "HEAD"}:
            await self.app(scope, receive, send)
            return

        auth_headers = Headers(scope=scope).getlist("authorization")
        token = b""
        if len(auth_headers) == 1:
            scheme, separator, credentials = auth_headers[0].partition(" ")
            if separator and scheme.lower() == "bearer":
                try:
                    token = credentials.encode("ascii")
                except UnicodeEncodeError:
                    pass
        if not token or not hmac.compare_digest(token, self.api_key):
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="agent-framework"'},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def _configured_values(name: str, default: str) -> list[str]:
    values = [value.strip() for value in os.environ.get(name, default).split(",")]
    values = [value for value in values if value]
    if not values:
        raise RuntimeError(f"{name} must contain at least one value")
    return values


def create_app(api_key: str) -> ASGIApp:
    validate_api_key(api_key)
    mcp = FastMCP(
        "agent-framework",
        instructions=(
            "Bridge to the agent-framework-service harness "
            "(LiteLLM) for delegated host-project work."
        ),
        host=HOST,
        port=PORT,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=False,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=_configured_values(
                "MCP_BRIDGE_ALLOWED_HOSTS",
                "localhost,localhost:*,127.0.0.1,127.0.0.1:*,"
                "agent-framework-mcp,agent-framework-mcp:*,"
                "videohead.duckdns.org,videohead.duckdns.org:*",
            ),
            allowed_origins=_configured_values(
                "MCP_BRIDGE_ALLOWED_ORIGINS",
                "https://videohead.duckdns.org,http://localhost:*,http://127.0.0.1:*",
            ),
        ),
    )
    mcp.add_tool(agent_chat)
    mcp.add_tool(agent_diagnostics)
    mcp.add_tool(agent_new_session)
    mcp.add_tool(agent_task_submit)
    mcp.add_tool(agent_task_status)
    mcp.add_tool(agent_task_resume)
    mcp.add_tool(agent_task_cancel)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @mcp.custom_route("/ready", methods=["GET"])
    async def ready(_request: Request) -> JSONResponse:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{AF_BASE.rstrip('/')}/ready")
                response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Agent framework readiness failed: %s", type(exc).__name__)
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @mcp.custom_route("/_authorize", methods=["GET"])
    async def authorize(_request: Request) -> Response:
        return Response(status_code=204)

    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuthMiddleware, api_key=api_key)
    return app


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s [mcp-http-bridge] %(message)s",
    )
    app = create_app(load_api_key())
    logger.info("Serving authenticated MCP on %s:%s/mcp", HOST, PORT)
    uvicorn.run(
        app,
        host=HOST,
        port=PORT,
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
    )


if __name__ == "__main__":
    main()
