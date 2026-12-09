"""Create a persistent bridge-key .env file without replacing an existing key."""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

from mcp_http_bridge import load_api_key_file


def initialize_secret(path: Path, uid: int, gid: int) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chown(path.parent, uid, gid)
    os.chmod(path.parent, 0o700)

    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise RuntimeError(f"MCP bridge environment file is not a regular file: {path}")
    else:
        with os.fdopen(fd, "w", encoding="ascii") as output:
            output.write(f"MCP_BRIDGE_API_KEY={secrets.token_hex(32)}\n")
            output.flush()
            os.fsync(output.fileno())

    os.chown(path, uid, gid, follow_symlinks=False)
    os.chmod(path, 0o600)
    load_api_key_file(path)


def main() -> None:
    path = Path(os.environ.get("MCP_BRIDGE_ENV_FILE", "/run/mcp-bridge/.env"))
    uid = int(os.environ.get("MCP_BRIDGE_UID", "1001"))
    gid = int(os.environ.get("MCP_BRIDGE_GID", "1005"))
    initialize_secret(path, uid, gid)
    print("MCP bridge key file is ready.")


if __name__ == "__main__":
    main()
